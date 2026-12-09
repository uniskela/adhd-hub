#!/usr/bin/env python3
"""Prove a Backlog scan started on one project cannot land on another.

Starts a scan on project ``alpha``, switches the Project picker to ``beta``
while the scan job is still running, then lets the job finish. ``beta`` must
stay without a scan and Create plan must stay disabled. A normal scan on
``alpha`` must still load, and repository text in the scan hint must render
as text, not markup.

Run: ``uv run --with playwright python scripts/backlog_project_switch_smoke.py``
"""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    with tempfile.TemporaryDirectory() as data:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        url = f"http://127.0.0.1:{port}"
        secret = secrets.token_urlsafe(42)
        env = dict(
            os.environ,
            ADHD_HUB_DATA_DIR=data,
            ADHD_HUB_HOST="127.0.0.1",
            ADHD_HUB_PORT=str(port),
            ADHD_HUB_AUTH_TOKEN=secret,
            ADHD_HUB_BACKLOG_ENABLED="true",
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

            job = {"polls": 0, "done": False}

            def wire(route) -> None:
                request = route.request
                path = request.url.split("/api/", 1)[1].split("?")[0]
                if path == "projects" and request.method == "GET":
                    route.fulfill(
                        json=[
                            {"slug": slug, "title": slug.upper(), "forge_connection_profile_id": "p"}
                            for slug in ("alpha", "beta")
                        ]
                    )
                elif path == "backlog/scans" and request.method == "POST":
                    route.fulfill(json={"job_id": "scan-job", "scan_id": "scan-alpha"})
                elif path == "forge/jobs/scan-job":
                    job["polls"] += 1
                    route.fulfill(json={"status": "done" if job["done"] else "running"})
                elif path == "backlog/scans/scan-alpha":
                    route.fulfill(
                        json={
                            "scan_id": "scan-alpha",
                            "project_slug": "alpha",
                            "status": "completed",
                            "issue_count": 7,
                            "repository": {"owner": "<b>owner</b>", "repo": "repo"},
                        }
                    )
                elif path == "backlog/scans/scan-alpha/items":
                    route.fulfill(json={"items": []})
                else:
                    route.fallback()

            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=["--no-sandbox"])
                page = browser.new_page(service_workers="block", viewport={"width": 1280, "height": 800})
                page.route("**/api/**", wire)
                page.goto(url + "/ui/")
                page.locator("#login-token").fill(secret)
                page.get_by_role("button", name="Sign in", exact=True).click()
                expect(page.locator("#app-shell")).to_be_visible()
                page.evaluate(
                    "async () => (await import('/ui/js/backlog.js')).openBacklog({projectSlug: 'alpha'})"
                )

                # Switch project while the alpha scan job is still running.
                page.locator("#btn-backlog-scan").click()
                for _ in range(50):
                    if job["polls"]:
                        break
                    page.wait_for_timeout(100)
                assert job["polls"], "scan job was never polled"
                page.select_option("#backlog-project", "beta")
                expect(page.locator("#backlog-project-label")).to_contain_text("BETA")
                job["done"] = True
                page.wait_for_timeout(1500)
                assert page.locator("#btn-backlog-plan").is_disabled(), "alpha scan leaked into beta"
                expect(page.locator("#backlog-overview-body")).to_contain_text("No scan yet")

                # Normal scan still lands, and repository text stays text.
                page.select_option("#backlog-project", "alpha")
                page.locator("#btn-backlog-scan").click()
                expect(page.locator("#btn-backlog-plan")).to_be_enabled()
                hint = page.locator("#backlog-scan-body .hint").first
                expect(hint).to_contain_text("<b>owner</b>/repo")
                assert page.locator("#backlog-scan-body .hint b").count() == 0, "scan hint rendered markup"
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=10)
    print("backlog_project_switch_smoke: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
