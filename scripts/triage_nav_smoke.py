"""Playwright regression: triage checks stay visible on Now after non-Now reloads.

Run: uv run --with playwright python scripts/triage_nav_smoke.py
Optional: ADHD_HUB_BROWSER_EXECUTABLE=/path/to/chromium
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

from playwright.sync_api import expect, sync_playwright

_PROGRESS_VIEW = "#progress-view"
_NOW_TRIAGE = "#now-triage"
_NOW_TRIAGE_ITEM = "#now-triage .triage-item"
_NOW_CHECKS = "#now-checks"
_MOBILE_PROGRESS = '.mobile-nav button[data-screen="progress"]'
_MOBILE_NOW = '.mobile-nav button[data-screen="now"]'
_ALPHA_STEP = "Stale alpha step"
_BETA_STEP = "Stale beta step"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _api(base: str, token: str, method: str, path: str, payload: dict | None = None) -> dict:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = Request(
        base + path,
        data=body,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _seed_stale_thread(base: str, token: str, db_path: Path, summary: str) -> str:
    created = _api(
        base,
        token,
        "POST",
        "/api/threads",
        {"summary": summary, "project_slug": "unclassified", "source_tool": "web"},
    )
    tid = created["id"]
    old = (datetime.now(UTC) - timedelta(days=10)).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE threads SET updated_at = ?, last_reminded_at = NULL, "
            "triage_snooze_until = NULL WHERE id = ?",
            (old, tid),
        )
        conn.commit()
    return tid


def _reload_and_wait_overview(page, view_selector: str) -> None:
    hits: list[int] = []

    def on_response(response) -> None:
        if response.url.endswith("/api/overview"):
            hits.append(response.status)

    page.on("response", on_response)
    try:
        page.reload()
        expect(page.locator(view_selector)).to_be_visible(timeout=10000)
        deadline = time.time() + 10
        while len(hits) < 2 and time.time() < deadline:
            page.wait_for_timeout(50)
        page.wait_for_timeout(150)
    finally:
        page.remove_listener("response", on_response)


def _sign_in(page, base: str, token: str) -> None:
    page.goto(base + "/ui/")
    page.locator("#login-token").fill(token)
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.locator("#app-shell")).to_be_visible(timeout=10000)


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    port = _free_port()
    token = secrets.token_urlsafe(18)
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="adhd-triage-smoke-") as tmp:
        data_dir = Path(tmp)
        env = {
            **os.environ,
            "ADHD_HUB_DATA_DIR": str(data_dir),
            "ADHD_HUB_AUTH_TOKEN": token,
            "ADHD_HUB_HOST": "127.0.0.1",
            "ADHD_HUB_PORT": str(port),
            "ADHD_HUB_STALE_DAYS": "3",
            "ADHD_HUB_REMIND_COOLDOWN_DAYS": "3",
            "ADHD_HUB_FORGE_PROVIDER": "none",
            "ADHD_HUB_OPENCLAW_WEBHOOK_URL": "",
            "PYTHONPATH": str(root / "src"),
        }
        server = subprocess.Popen(
            [sys.executable, "-m", "adhd_hub", "serve"],
            cwd=root,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(100):
                try:
                    urlopen(base + "/api/health", timeout=1).close()
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Temporary test server did not start")

            db_path = data_dir / "hub.sqlite3"
            tid_alpha = _seed_stale_thread(base, token, db_path, _ALPHA_STEP)
            tid_beta = _seed_stale_thread(base, token, db_path, _BETA_STEP)

            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path=os.environ.get("ADHD_HUB_BROWSER_EXECUTABLE"),
                    args=["--no-sandbox"],
                )
                errors: list[str] = []

                # Desktop navigation, reload, and "Yes, keep it" confirm action
                desktop = browser.new_context(viewport={"width": 1280, "height": 900})
                page = desktop.new_page()
                page.on("pageerror", lambda err: errors.append(str(err)))
                _sign_in(page, base, token)
                expect(page.locator(_NOW_TRIAGE_ITEM)).to_have_count(2)

                page.get_by_role("button", name="Progress", exact=True).click()
                _reload_and_wait_overview(page, _PROGRESS_VIEW)
                expect(page.locator(_NOW_CHECKS)).to_be_hidden()
                page.get_by_role("button", name="Now", exact=True).click()
                expect(page.locator(_NOW_TRIAGE_ITEM)).to_have_count(2)

                page.get_by_role("button", name="My work", exact=True).click()
                _reload_and_wait_overview(page, "#work-view")
                expect(page.locator(_NOW_CHECKS)).to_be_hidden()
                expect(page.locator("#needs-you")).to_be_hidden()
                page.get_by_role("button", name="Now", exact=True).click()
                expect(page.locator(_NOW_TRIAGE_ITEM)).to_have_count(2)

                alpha = page.locator(_NOW_TRIAGE_ITEM, has_text=_ALPHA_STEP)
                alpha.get_by_role("button", name="Yes, keep it", exact=True).click()
                expect(page.locator(_NOW_TRIAGE_ITEM)).to_have_count(1)
                expect(page.locator(_NOW_TRIAGE)).not_to_contain_text(_ALPHA_STEP)
                alpha_state = _api(base, token, "GET", f"/api/threads/{tid_alpha}")
                assert alpha_state["status"] == "open" and alpha_state["needs_triage"] is False

                page.get_by_role("button", name="Progress", exact=True).click()
                _reload_and_wait_overview(page, _PROGRESS_VIEW)
                page.get_by_role("button", name="Now", exact=True).click()
                expect(page.locator(_NOW_TRIAGE_ITEM)).to_have_count(1)
                expect(page.locator(_NOW_TRIAGE)).to_contain_text(_BETA_STEP)
                desktop.close()

                # Mobile navigation, reload, overflow check, and "Ask me next week" snooze action
                mobile = browser.new_context(
                    viewport={"width": 390, "height": 844},
                    is_mobile=True,
                    has_touch=True,
                )
                mpage = mobile.new_page()
                mpage.on("pageerror", lambda err: errors.append(str(err)))
                _sign_in(mpage, base, token)

                mpage.locator(_MOBILE_PROGRESS).click()
                _reload_and_wait_overview(mpage, _PROGRESS_VIEW)
                expect(mpage.locator(_NOW_CHECKS)).to_be_hidden()

                mpage.locator('.mobile-nav button[data-screen="work"]').click()
                expect(mpage.locator("#work-view")).to_be_visible()
                expect(mpage.locator(_NOW_CHECKS)).to_be_hidden()

                mpage.locator(_MOBILE_NOW).click()
                expect(mpage.locator("#now-view")).to_be_visible()
                beta = mpage.locator(_NOW_TRIAGE_ITEM, has_text=_BETA_STEP)
                expect(beta).to_be_visible()
                assert mpage.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")

                beta.get_by_role("button", name="Ask me next week", exact=True).click()
                expect(mpage.locator(_NOW_TRIAGE)).to_be_hidden()
                expect(mpage.locator(_NOW_CHECKS)).to_be_hidden()
                beta_state = _api(base, token, "GET", f"/api/threads/{tid_beta}")
                assert beta_state["status"] == "open" and beta_state["needs_triage"] is False

                mpage.locator(_MOBILE_PROGRESS).click()
                _reload_and_wait_overview(mpage, _PROGRESS_VIEW)
                mpage.locator(_MOBILE_NOW).click()
                expect(mpage.locator(_NOW_TRIAGE)).to_be_hidden()
                expect(mpage.locator(_NOW_CHECKS)).to_be_hidden()
                mobile.close()

                assert not errors, errors
                browser.close()
                print("PASS: triage_nav_smoke (desktop + mobile nav, reload, confirm, snooze; no JS errors)")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
