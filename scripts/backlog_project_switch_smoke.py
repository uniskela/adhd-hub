#!/usr/bin/env python3
"""Prove Backlog async work started on one project cannot land on another.

Covers two paths, each switching the Project picker from ``alpha`` to ``beta``
while ``alpha`` work is still in flight:

1. A scan started with **Scan backlog** whose job finishes after the switch.
2. A saved scan opened with ``openBacklog({scanId})`` (the backlog health
   **Review backlog** link) whose scan fetch returns after the switch.

``beta`` must stay without a scan and Create plan must stay disabled. A normal
scan on ``alpha`` must still load, and repository text in the scan hint must
render as text, not markup.

Run: ``uv run --with playwright python scripts/backlog_project_switch_smoke.py``
"""

from __future__ import annotations

import contextlib
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SCAN = {
    "scan_id": "scan-alpha",
    "project_slug": "alpha",
    "status": "completed",
    "issue_count": 7,
    "repository": {"owner": "<b>owner</b>", "repo": "repo"},
}
PROJECT_PICKER = "#backlog-project"
PROJECT_LABEL = "#backlog-project-label"
OPEN_SCAN = "async (args) => (await import('/ui/js/backlog.js')).openBacklog(args)"


@contextlib.contextmanager
def running_hub() -> Iterator[tuple[str, str]]:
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
            wait_for_health(url)
            yield url, secret
        finally:
            server.terminate()
            server.wait(timeout=10)


def wait_for_health(url: str) -> None:
    for _ in range(100):
        try:
            urlopen(url + "/api/health", timeout=1).close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Hub unavailable")


def make_wire(fixture: dict):
    """Mock the Backlog API. ``fixture['hold_scan']`` parks scan fetches."""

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
            fixture["polls"] += 1
            route.fulfill(json={"status": "done" if fixture["job_done"] else "running"})
        elif path == "backlog/scans/scan-alpha" and fixture["hold_scan"]:
            fixture["held"].append(route)
        elif path == "backlog/scans/scan-alpha":
            route.fulfill(json=SCAN)
        elif path == "backlog/scans/scan-alpha/items":
            route.fulfill(json={"items": []})
        else:
            route.fallback()

    return wire


def wait_until(page: Page, predicate, message: str) -> None:
    for _ in range(50):
        if predicate():
            return
        page.wait_for_timeout(100)
    raise AssertionError(message)


def assert_beta_untouched(page: Page, message: str) -> None:
    expect(page.locator(PROJECT_LABEL)).to_contain_text("BETA")
    assert page.locator("#btn-backlog-plan").is_disabled(), message
    expect(page.locator("#backlog-overview-body")).to_contain_text("No scan yet")


def check_scan_switch(page: Page, fixture: dict) -> None:
    page.evaluate(OPEN_SCAN, {"projectSlug": "alpha"})
    page.locator("#btn-backlog-scan").click()
    wait_until(page, lambda: fixture["polls"] > 0, "scan job was never polled")
    page.select_option(PROJECT_PICKER, "beta")
    fixture["job_done"] = True
    page.wait_for_timeout(1500)
    assert_beta_untouched(page, "scan job result leaked into beta")


def check_open_scan_switch(page: Page, fixture: dict) -> None:
    page.select_option(PROJECT_PICKER, "alpha")
    expect(page.locator(PROJECT_LABEL)).to_contain_text("ALPHA")
    fixture["hold_scan"] = True
    page.evaluate(
        f"() => {{ ({OPEN_SCAN})({{projectSlug: 'alpha', scanId: 'scan-alpha'}}); }}"
    )
    wait_until(page, lambda: bool(fixture["held"]), "saved scan was never fetched")
    page.select_option(PROJECT_PICKER, "beta")
    expect(page.locator(PROJECT_LABEL)).to_contain_text("BETA")
    fixture["hold_scan"] = False
    fixture["held"].pop().fulfill(json=SCAN)
    page.wait_for_timeout(1000)
    assert_beta_untouched(page, "saved scan leaked into beta")


def check_normal_scan(page: Page) -> None:
    page.select_option(PROJECT_PICKER, "alpha")
    page.locator("#btn-backlog-scan").click()
    expect(page.locator("#btn-backlog-plan")).to_be_enabled()
    hint = page.locator("#backlog-scan-body .hint").first
    expect(hint).to_contain_text("<b>owner</b>/repo")
    assert page.locator("#backlog-scan-body .hint b").count() == 0, "scan hint rendered markup"


def main() -> int:
    fixture = {"polls": 0, "job_done": False, "hold_scan": False, "held": []}
    with running_hub() as (url, secret), sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page(service_workers="block", viewport={"width": 1280, "height": 800})
        page.route("**/api/**", make_wire(fixture))
        page.goto(url + "/ui/")
        page.locator("#login-token").fill(secret)
        page.get_by_role("button", name="Sign in", exact=True).click()
        expect(page.locator("#app-shell")).to_be_visible()
        check_scan_switch(page, fixture)
        check_open_scan_switch(page, fixture)
        check_normal_scan(page)
        browser.close()
    print("backlog_project_switch_smoke: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
