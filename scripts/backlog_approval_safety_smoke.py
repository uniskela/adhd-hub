#!/usr/bin/env python3
"""Browser regression for confirmation binding, AI terminal failure, focus, and submit guard.

Run: uv run --with playwright python scripts/backlog_approval_safety_smoke.py
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from copy import deepcopy
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

from adhd_hub.backlog.reconciliation import GITHUB_CLOSE_NOTICE
from adhd_hub.backlog.scanner import digest

ROOT = Path(__file__).resolve().parents[1]
CONFIRM_HASH = "#backlog-confirm-body code"


def approval_fixture(phase, plan_id, project_slug, version, numbers, provider="github"):
    fixtures = json.loads((ROOT / "tests/fixtures/backlog/approval-manifests-v1.json").read_text())
    template = fixtures[provider][phase]
    manifest = {key: value for key, value in template.items() if key not in {"schema_version", "approval_hash"}}
    manifest.update(plan_id=plan_id, project_slug=project_slug, version=version)
    row = manifest["items"][0]
    manifest["items"] = []
    for number in numbers:
        item = deepcopy(row)
        item.update(number=number, identity=row["identity"] | {"number": number})
        if phase == "local":
            item.update(root=number, thread_id=f"thread-{number}")
        manifest["items"].append(item)
    if phase == "remote":
        manifest.update(expected_close_count=len(numbers), expected_comment_count=len(numbers))
        if provider == "github":
            manifest["github_status_notice"] = GITHUB_CLOSE_NOTICE
    return manifest


def pending_fixture(manifest, action_id="synthetic-action", approval_hash=None):
    phase = manifest["phase"]
    return {
        "pending": True,
        "action": {
            "id": action_id,
            "kind": "backlog_plan_apply" if phase == "local" else "backlog_remote_reconcile",
            "status": "pending",
            "payload": {"manifest": manifest, "approval_hash": approval_hash or digest(manifest)},
        },
    }


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="fbm-approval-out-") as out_dir, tempfile.TemporaryDirectory(
        prefix="fbm-approval-"
    ) as data, socket.socket() as sock:
        out = Path(os.environ.get("ADHD_HUB_SCREENSHOT_DIR", out_dir))
        out.mkdir(parents=True, exist_ok=True)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        url = f"http://127.0.0.1:{port}"
        secret = secrets.token_urlsafe(42)
        operator = secrets.token_urlsafe(42)
        env = dict(
            os.environ,
            ADHD_HUB_DATA_DIR=data,
            ADHD_HUB_HOST="127.0.0.1",
            ADHD_HUB_PORT=str(port),
            ADHD_HUB_AUTH_TOKEN=secret,
            ADHD_HUB_BACKLOG_ENABLED="true",
            ADHD_HUB_BACKLOG_OPERATOR_KEY=operator,
            ADHD_HUB_FORGE_PROVIDER="none",
            ADHD_HUB_OPENCLAW_WEBHOOK_URL="",
        )
        server = subprocess.Popen(
            [sys.executable, "-m", "adhd_hub", "serve"],
            env=env,
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(100):
                try:
                    urlopen(url + "/api/health", timeout=1).close()
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Hub unavailable")

            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=["--no-sandbox"])
                page = browser.new_page(
                    service_workers="block",
                    viewport={"width": 390, "height": 820},
                    reduced_motion="reduce",
                    has_touch=True,
                )
                page.goto(url + "/ui/")
                page.locator("#login-token").fill(secret)
                page.get_by_role("button", name="Sign in", exact=True).click()
                expect(page.locator("#app-shell")).to_be_visible()

                record = {
                    "revision": 1,
                    "state": "draft",
                    "reject_ai": True,
                    "ai_job": "done",
                    "submit": [],
                    "approvals": [],
                    "held_submit": [],
                    "hold": False,
                    "preview_delay_ms": 0,
                    "preview_queue": [],
                    "reject_remote": True,
                }
                rows = [
                    {
                        "issue_number": n,
                        "disposition": "migrate",
                        "protection_flags": [],
                        "proposed_fields": {"title": f"Fixture {n}", "goal": "Demo outcome"},
                        "destination": {"kind": "new_thread"},
                    }
                    for n in range(1, 9)
                ]
                scanrows = [
                    {
                        "issue": {
                            "identity": {"number": n},
                            "title": f"Synthetic issue {n}",
                            "labels": [],
                            "protection_flags": [],
                            "structured": {"goal": "one goal"},
                            "canonical_url": "https://example.invalid/fixtures",
                        },
                        "deterministic": {"disposition": "migrate", "evidence": []},
                    }
                    for n in range(1, 9)
                ]

                def plan():
                    return {
                        "plan_id": "demo-plan",
                        "project_slug": "fixture-project",
                        "version": record["revision"],
                        "scan_id": get_manifest("local")["scan_id"],
                        "policy_hash": get_manifest("local")["policy_hash"],
                        "state": record["state"],
                        "items": rows,
                    }

                def get_manifest(phase, numbers=range(1, 9)):
                    manifest = approval_fixture(
                        phase, "demo-plan", "fixture-project", record["revision"], numbers,
                    )
                    if phase == "remote":
                        local = get_manifest("local")
                        manifest.update(scan_id=local["scan_id"], policy_hash=local["policy_hash"])
                    return manifest

                def reply_submit(route, phase):
                    route.fulfill(json=pending_fixture(get_manifest(phase)))

                def wire(route):
                    request = route.request
                    path = request.url.split("/api/", 1)[1].split("?")[0]
                    payload = request.post_data_json if request.method in ("POST", "PATCH") else None
                    if path == "projects" and request.method == "GET":
                        # Backlog only offers projects with an Issue sync connection.
                        route.fulfill(
                            json=[
                                {"slug": slug, "title": slug, "forge_connection_profile_id": "fixture-profile"}
                                for slug in ("fixture-project", "another-project")
                            ]
                        )
                    elif path == "backlog/scans" and request.method == "POST":
                        route.fulfill(json={"job_id": "scan-job", "scan_id": "fixture-scan"})
                    elif path == "forge/jobs/scan-job":
                        route.fulfill(json={"status": "done"})
                    elif path == "forge/jobs/ai-job":
                        route.fulfill(json={"status": record["ai_job"]})
                    elif path == "backlog/scans/fixture-scan":
                        route.fulfill(
                            json={
                                "status": "completed",
                                "scan_id": "fixture-scan",
                                "project_slug": "fixture-project",
                                "issue_count": 8,
                                "repository": {"owner": "fixture", "repo": "example"},
                            }
                        )
                    elif path == "backlog/scans/fixture-scan/items":
                        route.fulfill(json={"items": scanrows})
                    elif path == "backlog/scans/fixture-scan/ai-suggestions":
                        if record["reject_ai"]:
                            route.fulfill(status=403, json={"detail": "ai_not_opted_in"})
                        else:
                            route.fulfill(json={"job_id": "ai-job"})
                    elif path == "backlog/plans":
                        route.fulfill(json=plan())
                    elif path == "backlog/plans/demo-plan":
                        if request.method == "PATCH":
                            record["revision"] += 1
                            rows[0]["proposed_fields"].update(
                                (payload or {}).get("items", [{}])[0].get("proposed_fields") or {}
                            )
                        route.fulfill(json=plan())
                    elif path == "backlog/plans/demo-plan/preview":
                        phase = (payload or {}).get("phase")
                        if phase == "remote" and record["reject_remote"]:
                            route.fulfill(status=409, json={"detail": "remote preview rejected fixture"})
                            return

                        def fulfill_preview():
                            manifest = get_manifest(phase, payload.get("issue_numbers", range(1, 9)))
                            route.fulfill(json=manifest | {"schema_version": 1, "approval_hash": digest(manifest)})

                        delay = record["preview_delay_ms"]
                        if delay:
                            record["preview_queue"].append(fulfill_preview)
                            page.wait_for_timeout(delay)
                            if record["preview_queue"] and record["preview_queue"][0] is fulfill_preview:
                                record["preview_queue"].pop(0)
                                fulfill_preview()
                        else:
                            fulfill_preview()
                    elif path == "backlog/plans/demo-plan/submit":
                        record["submit"].append((payload or {}).get("phase"))
                        if record["hold"]:
                            record["held_submit"].append((route, (payload or {}).get("phase")))
                        else:
                            reply_submit(route, (payload or {}).get("phase"))
                    elif path == "pending-actions/synthetic-action/approve":
                        record["approvals"].append((payload or {}).get("approval_hash"))
                        record["state"] = "local_applied"
                        route.fulfill(json={"operation_id": "fixture-op"})
                    elif path == "backlog/operations/fixture-op":
                        route.fulfill(
                            json={
                                "operation_id": "fixture-op",
                                "status": "completed",
                                "phase": "local",
                                "steps": [],
                            }
                        )
                    else:
                        route.fallback()

                page.route("**/api/**", wire)

                def choose(step: str) -> None:
                    if page.locator(".backlog-stepper-menu").is_visible():
                        menu = page.locator(".backlog-stepper-menu")
                        if not menu.evaluate("el => el.open"):
                            menu.locator("summary").click()
                        menu.locator(f'button[data-backlog-step="{step}"]').click()
                    else:
                        page.locator(
                            f'.backlog-wizard-full button[data-backlog-step="{step}"]'
                        ).click()

                page.evaluate(
                    "async () => (await import('/ui/js/backlog.js')).openBacklog({projectSlug: 'fixture-project'})"
                )
                page.locator("#btn-backlog-scan").click()
                expect(page.locator('[data-backlog-panel="scan"]')).to_be_visible()
                page.locator("#btn-backlog-plan").click()
                expect(page.locator('[data-backlog-panel="plan"]')).to_be_visible()
                page.locator("#btn-backlog-preview-local").click()
                expect(page.locator(CONFIRM_HASH)).to_have_text(digest(get_manifest("local")))
                expect(page.locator("#btn-backlog-approve-local")).to_be_enabled()

                # Focus after next step
                page.locator('[data-backlog-step-nav="next"]').focus()
                page.keyboard.press("Enter")
                expect(page.locator('[data-backlog-panel="progress"]')).to_be_visible()
                focus_after_next = page.evaluate(
                    "document.activeElement.tagName + ':' + (document.activeElement.textContent || '').trim()"
                )
                print("NEXT_FOCUS", focus_after_next, flush=True)
                assert focus_after_next.startswith("H2:"), focus_after_next

                choose("suggestions")
                page.locator("#btn-backlog-ai").click()
                expect(page.locator("#backlog-ai-status")).to_be_visible()
                expect(page.locator("#toast-host")).to_contain_text("not enabled")
                record["reject_ai"] = False
                record["ai_job"] = "failed"
                page.locator("#btn-backlog-ai").click()
                expect(page.locator("#backlog-ai-status")).to_contain_text("AI analysis failed")
                toast = page.locator("#toast-host").inner_text()
                assert "AI suggestions refreshed" not in toast
                print(
                    "AI_JOB_FAILED",
                    json.dumps({"success_toast": False, "inline": True}),
                    flush=True,
                )

                choose("plan")
                title = page.locator('[data-plan-issue="1"] [data-field="title"]')
                title.fill("Changed after preview")
                title.press("Tab")
                expect(page.locator("#toast-host")).to_contain_text("Plan updated")
                choose("confirm")
                print(
                    "AFTER_PLAN_EDIT",
                    json.dumps(
                        {
                            "approve_enabled": page.locator("#btn-backlog-approve-local").is_enabled(),
                            "hash_visible": page.locator(CONFIRM_HASH).count() > 0,
                        }
                    ),
                    flush=True,
                )
                assert page.locator("#btn-backlog-approve-local").is_disabled()

                # Restore a valid local preview then switch project.
                choose("plan")
                page.locator("#btn-backlog-preview-local").click()
                expect(page.locator("#btn-backlog-approve-local")).to_be_enabled()
                page.evaluate(
                    "(async () => { const m = await import('/ui/js/backlog.js'); await m.openBacklog({projectSlug:'another-project'}); })()"
                )
                choose("confirm")
                stale = {
                    "label": page.locator("#backlog-project-label").inner_text(),
                    "old_hash_visible": page.locator(CONFIRM_HASH).count() > 0,
                    "approve_enabled": page.locator("#btn-backlog-approve-local").is_enabled(),
                }
                print("STALE_PROJECT", json.dumps(stale), flush=True)
                assert "another-project" in stale["label"]
                assert not stale["approve_enabled"]
                assert not stale["old_hash_visible"]

                # Return and preview again for submit guard.
                page.evaluate(
                    "(async () => { const m = await import('/ui/js/backlog.js'); await m.openBacklog({projectSlug:'fixture-project'}); })()"
                )
                # Re-scan/plan for the restored project context.
                page.locator("#btn-backlog-scan").click()
                expect(page.locator('[data-backlog-panel="scan"]')).to_be_visible()
                page.locator("#btn-backlog-plan").click()
                page.locator("#btn-backlog-preview-local").click()
                expect(page.locator("#btn-backlog-approve-local")).to_be_enabled()

                record["hold"] = True
                page.locator("#btn-backlog-approve-local").click()
                dlg = page.locator("#confirm-dialog")
                expect(dlg).to_be_visible()
                page.locator("#backlog-operator-key").fill(operator)
                page.locator("#confirm-yes").click()
                page.wait_for_timeout(150)
                # Second activation must not open another dialog while in-flight.
                page.locator("#btn-backlog-approve-local").click(force=True)
                page.wait_for_timeout(100)
                open_dialogs = page.locator("dialog[open]").count()
                print(
                    "IN_FLIGHT",
                    json.dumps(
                        {
                            "held": len(record["held_submit"]),
                            "open_dialogs": open_dialogs,
                            "approve_enabled": page.locator("#btn-backlog-approve-local").is_enabled(),
                        }
                    ),
                    flush=True,
                )
                assert len(record["held_submit"]) == 1
                assert not page.locator("#btn-backlog-approve-local").is_enabled()

                record["hold"] = False
                for route, phase in list(record["held_submit"]):
                    reply_submit(route, phase)
                record["held_submit"].clear()
                expect(page.locator('[data-backlog-panel="progress"]')).to_be_visible()

                page.locator("#btn-backlog-preview-remote").click()
                expect(page.locator("#toast-host")).to_contain_text("remote preview rejected fixture")
                choose("closure")
                remote = {
                    "approve_enabled": page.locator("#btn-backlog-approve-remote").is_enabled(),
                    "renders_old_hash": page.locator("#backlog-closure-body code").count() > 0,
                }
                print("FAILED_REMOTE_PREVIEW", json.dumps(remote), flush=True)
                assert not remote["approve_enabled"]
                assert not remote["renders_old_hash"]

                record["reject_remote"] = False
                choose("progress")
                page.locator("#btn-backlog-preview-remote").click()
                expect(page.locator("#backlog-closure-body")).to_contain_text(GITHUB_CLOSE_NOTICE)
                expect(page.locator("#btn-backlog-approve-remote")).to_be_enabled()
                print("GITHUB_STATUS_DISCLOSURE visible before remote approval", flush=True)

                # Desktop sizing check
                page.set_viewport_size({"width": 1280, "height": 900})
                page.evaluate(
                    "(async () => { const m = await import('/ui/js/backlog.js'); await m.openBacklog({projectSlug:'fixture-project'}); })()"
                )
                page.locator("#btn-backlog-scan").click()
                page.locator("#btn-backlog-plan").click()
                page.locator("#btn-backlog-preview-local").click()
                expect(page.locator('[data-backlog-panel="confirm"]')).to_be_visible()
                expect(page.locator("#btn-backlog-approve-local")).to_be_visible()
                metrics = page.evaluate(
                    """() => {
                      const btn = document.querySelector('#btn-backlog-approve-local');
                      const panel = document.querySelector('[data-backlog-panel="confirm"]');
                      const box = btn.getBoundingClientRect();
                      const panelBox = panel.getBoundingClientRect();
                      return {
                        width: Math.round(box.width),
                        panel_width: Math.round(panelBox.width),
                        view: innerWidth,
                      };
                    }"""
                )
                print("DESKTOP_APPROVE_WIDTH", json.dumps(metrics), flush=True)
                assert metrics["width"] > 120, metrics
                assert metrics["width"] < metrics["panel_width"] * 0.7, metrics
                page.screenshot(path=str(out / "desktop-confirm-1280.png"))
                page.set_viewport_size({"width": 390, "height": 820})
                expect(page.locator("#btn-backlog-approve-local")).to_be_visible()
                mobile = page.evaluate(
                    """() => {
                      const btn = document.querySelector('#btn-backlog-approve-local');
                      const panel = document.querySelector('[data-backlog-panel="confirm"]');
                      return {
                        width: Math.round(btn.getBoundingClientRect().width),
                        panel_width: Math.round(panel.getBoundingClientRect().width),
                      };
                    }"""
                )
                print("MOBILE_APPROVE_WIDTH", json.dumps(mobile), flush=True)
                assert mobile["width"] >= mobile["panel_width"] * 0.8, mobile
                page.screenshot(path=str(out / "mobile-confirm-390.png"))

                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=10)

    print("backlog_approval_safety_smoke: ok", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
