"""Exercise the dashboard against a temporary hub (requires Playwright + Chromium).

Run: uv run --with playwright python scripts/browser_smoke.py
Use --backlog-auth-only for the focused interactive sign-in regression.
Optional: ADHD_HUB_BROWSER_EXECUTABLE=/path/to/chromium
Screenshots: ADHD_HUB_SCREENSHOT_DIR=/tmp/adhd-hub-preview (default)
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright

_CALENDAR_SUMMARY = "#completion-calendar > summary"
_CALENDAR_BODY = ".completion-calendar-body"
_PROGRESS_VIEW = "#progress-view"
_BACKLOG_WIZARD_FULL = "#backlog-wizard-nav .backlog-wizard-full"


def backlog_auth_regression(page, base, token):
    nav = page.locator('[data-screen="backlog"][data-backlog-enabled]').first
    gate = page.locator("#login-gate")
    shell = page.locator("#app-shell")

    def sign_in(value):
        expect(gate).to_be_visible()
        page.locator("#login-token").fill(value)
        page.get_by_role("button", name="Sign in", exact=True).click()

    def sign_out():
        page.get_by_role("button", name="Settings", exact=True).click()
        page.get_by_role("tab", name="Account", exact=True).click()
        page.locator("#btn-logout").click()
        expect(gate).to_be_visible()
        assert nav.get_attribute("hidden") is not None

    page.goto(base + "/ui")
    page.evaluate("window.backlogLoginRegression = true")
    sign_in("wrong")
    expect(page.locator("#login-error")).to_contain_text("not accepted")
    sign_in(token)
    expect(shell).to_be_visible()
    expect(nav).to_be_visible()
    assert page.evaluate("window.backlogLoginRegression") is True
    sign_out()

    def availability_handler(response):
        def handle(route):
            if response in {"enabled", "disabled"}:
                route.fulfill(json={"backlog_available": response == "enabled"})
            elif response == "failed":
                route.abort()
            else:
                route.fulfill(status=401 if response == "expired" else 403, json={})
        return handle

    endpoint = "**/api/ai/config"
    for response in ("disabled", "forbidden", "failed", "expired", "enabled"):
        availability = availability_handler(response)
        page.route(endpoint, availability)
        if response == "failed":
            with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith("/api/ai/config")):
                sign_in(token)
        else:
            with page.expect_response(endpoint) as request:
                sign_in(token)
            request.value.finished()
        if response == "expired":
            expect(gate).to_be_visible()
            expect(page.locator("#login-error")).to_contain_text("Your session ended")
            assert nav.get_attribute("hidden") is not None
        else:
            expect(shell).to_be_visible()
            if response == "enabled":
                expect(nav).to_be_visible()
            else:
                expect(nav).to_be_hidden()
            sign_out()
        page.unroute(endpoint, availability)
    assert page.evaluate("window.backlogLoginRegression") is True
    print("PASS: Backlog availability on interactive sign-in, re-login, errors and session expiry")


def main():
    root = Path(__file__).resolve().parents[1]
    reader_qa_only = "--reader-qa-only" in sys.argv
    screenshots = Path(os.environ.get("ADHD_HUB_SCREENSHOT_DIR", "/tmp/adhd-hub-preview"))
    screenshots.mkdir(parents=True, exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    token = secrets.token_urlsafe(32)
    password = "a little progress every day"

    def seed(path, payload):
        request = Request(
            base + "/api" + path,
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=10) as response:
            return json.load(response)

    def api_call(method, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        request = Request(
            base + "/api" + path,
            data=body,
            method=method,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=10) as response:
            return json.load(response)

    with tempfile.TemporaryDirectory(prefix="adhd-hub-browser-") as data:
        env = {
            **os.environ,
            "ADHD_HUB_AUTH_TOKEN": token,
            "ADHD_HUB_DATA_DIR": data,
            "ADHD_HUB_HOST": "127.0.0.1",
            "ADHD_HUB_PORT": str(port),
            "ADHD_HUB_FORGE_PROVIDER": "none",
            "ADHD_HUB_OPENCLAW_WEBHOOK_URL": "",
            # Synthetic Hub only — no live forge migration in this smoke.
            "ADHD_HUB_BACKLOG_ENABLED": "true",
            "ADHD_HUB_BACKLOG_OPERATOR_KEY": secrets.token_urlsafe(40),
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
            for slug, title, project_repo in [
                ("my-website", "Personal website", "https://github.com/example/my-website"),
                ("learning", "Learning corner", None),
                ("home", "Little life admin", None),
            ]:
                project = {"slug": slug, "title": title, "repo_url": project_repo}
                if slug == "my-website":
                    project["forge_connection_profile_id"] = "browser-fixture"
                seed("/projects", project)
            # A reminder that is already due shows as a Gentle check on Now.
            seed(
                "/reminders",
                {
                    "message": "Stretch, then open the draft",
                    "kind": "once",
                    "due_at": (datetime.now(UTC) - timedelta(minutes=10)).isoformat(),
                },
            )
            for summary, slug, status in [
                ("Collect a few homepage ideas", "my-website", "done"),
                ("Make a place for project notes", "learning", "done"),
                ("Write down one thing I learned", "learning", "open"),
                ("Find the appointment email", "home", "open"),
                ("Pick a photo for the about page", "my-website", "open"),
                ("Write the first sentence of my homepage", "my-website", "open"),
            ]:
                seed(
                    "/threads",
                    {
                        "summary": summary,
                        "project_slug": slug,
                        "status": status,
                        "source_tool": "web",
                    },
                )
            seed(
                "/progress",
                {
                    "project_slug": "my-website",
                    "content": "## Next visit\n\n- **Choose a photo**\n- Write the intro\n\n<script>alert(1)</script>",
                    "title": "Website notes",
                },
            )
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path=os.environ.get("ADHD_HUB_BROWSER_EXECUTABLE"),
                    args=["--no-sandbox"],
                )
                if "--backlog-auth-only" in sys.argv:
                    page = browser.new_page(service_workers="block", viewport={"width": 1440, "height": 1080})
                    backlog_auth_regression(page, base, token)
                    browser.close()
                    return
                page = browser.new_page(
                    viewport={"width": 1440, "height": 1080}, reduced_motion="reduce"
                )
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base + "/ui")
                expect(page.locator("#login-gate")).to_be_visible()
                expect(page.locator("#app-shell")).to_be_hidden()
                page.evaluate("localStorage.setItem(\"adhd_hub_theme\", \"light\")"); page.reload()
                page.screenshot(path=str(screenshots / "login-light.png"), full_page=True)
                page.evaluate("localStorage.setItem(\"adhd_hub_theme\", \"dark\")"); page.reload()
                page.reload()
                expect(page.locator("html")).to_have_attribute("data-theme", "dark")
                page.screenshot(path=str(screenshots / "login-dark.png"), full_page=True)
                page.evaluate("localStorage.setItem(\"adhd_hub_theme\", \"system\")"); page.reload()
                page.emulate_media(color_scheme="light")
                expect(page.locator("html")).to_have_attribute("data-theme", "light")
                page.emulate_media(color_scheme="dark")
                expect(page.locator("html")).to_have_attribute("data-theme", "dark")
                page.locator("#login-token").fill("wrong")
                page.get_by_role("button", name="Sign in", exact=True).click()
                expect(page.locator("#login-error")).to_contain_text("not accepted")
                page.locator("#login-token").fill(token)
                page.get_by_role("button", name="Sign in", exact=True).click()
                expect(page.locator("#app-shell")).to_be_visible()
                expect(page.locator(".appearance-bar")).to_have_count(0)
                expect(page.locator(".app-header")).to_be_visible()
                expect(page.locator(".mobile-nav")).to_have_count(1)
                expect(page.locator("#login-gate")).to_be_hidden()
                expect(page.locator("#now-view")).to_be_visible()
                expect(page.locator("#work-view")).to_be_hidden()
                expect(page.locator(_PROGRESS_VIEW)).to_be_hidden()
                page.get_by_role("button", name="Settings", exact=True).click()
                page.get_by_role("tab", name="Account", exact=True).click()
                page.get_by_role("button", name="Create password", exact=True).click()
                page.locator("#password-current").fill(token)
                page.locator("#password-new").fill(password)
                page.locator("#password-confirm").fill("these words do not match")
                page.get_by_role("button", name="Save password", exact=True).click()
                expect(page.locator("#password-error")).to_contain_text("don’t match")
                page.locator("#password-confirm").fill(password)
                page.get_by_role("button", name="Save password", exact=True).click()
                expect(page.locator("#password-dialog")).to_be_hidden()
                expect(page.locator("#password-banner")).to_be_hidden()
                page.get_by_role("button", name="Settings", exact=True).click()
                page.get_by_role("tab", name="Account", exact=True).click()
                page.get_by_role("button", name="Log out", exact=True).click()
                expect(page.locator("#login-label")).to_have_text("Password")
                page.locator("#login-token").fill(password)
                page.get_by_role("button", name="Show password", exact=True).click()
                expect(page.locator("#login-token")).to_have_attribute("type", "text")
                page.get_by_role("button", name="Sign in", exact=True).click()
                expect(page.locator("#app-shell")).to_be_visible()
                assert page.evaluate('localStorage.getItem("adhd_hub_token")') is None
                assert "adhd_hub_session" not in page.evaluate("document.cookie")
                page.reload()
                expect(page.locator("#app-shell")).to_be_visible()
                reminder = page.locator("#now-reminders .check-item")
                expect(reminder).to_contain_text("Stretch, then open the draft")
                expect(reminder).to_contain_text(re.compile(r"due \d+ minutes ago"))
                # Disabled Clock-Off stays off the Now screen.
                expect(page.locator("#clock-off-status")).to_be_hidden()
                page.get_by_role("button", name="Settings", exact=True).click()
                expect(page.locator("#clock-off-fields")).to_be_hidden()
                page.locator("#clock-off-enabled").focus()

                def prefs_put(response):
                    return "/api/prefs" in response.url and response.request.method == "PUT"

                with page.expect_response(prefs_put) as saved:
                    page.keyboard.press("Space")
                assert saved.value.ok
                expect(page.locator("#clock-off-enabled")).to_be_checked()
                expect(page.locator("#clock-off-fields")).to_be_visible()
                page.locator("[data-clock-day='5']").focus()
                with page.expect_response(prefs_put) as saved_day:
                    page.keyboard.press("Space")
                assert saved_day.value.ok
                expect(page.locator("[data-clock-day='5']")).to_be_checked()
                page.locator("#clock-off-lead").fill("20")
                with page.expect_response(prefs_put) as saved_lead:
                    page.locator("#clock-off-lead").press("Tab")
                assert saved_lead.value.ok
                page.reload()
                page.get_by_role("button", name="Settings", exact=True).click()
                expect(page.locator("#clock-off-enabled")).to_be_checked()
                expect(page.locator("[data-clock-day='5']")).to_be_checked()
                expect(page.locator("#clock-off-lead")).to_have_value("20")
                hub_zone = ZoneInfo(api_call("GET", "/prefs")["timezone"])
                now_local = datetime.now(hub_zone)
                later = now_local + timedelta(minutes=10)
                if later.date() != now_local.date():
                    later = now_local - timedelta(minutes=1)
                api_call(
                    "PUT",
                    "/prefs",
                    {
                        "clock_off": {
                            "enabled": True,
                            "active_days": [0, 1, 2, 3, 4, 5, 6],
                            "clock_off_time": later.strftime("%H:%M"),
                            "wind_down_minutes": 30,
                        }
                    },
                )
                page.reload()
                expect(page.locator("#clock-off-status")).to_be_visible()
                expect(page.locator("#clock-off-status-title")).to_have_text(
                    "Save your next step before finishing"
                )
                expect(page.locator("dialog[open]")).to_have_count(0)
                quiet = page.locator("#clock-off-status").inner_text().lower()
                for word in ("streak", "alarm", "guilt", "failed", "overdue"):
                    assert word not in quiet
                assert page.locator("#clock-off-status").evaluate(
                    "el => getComputedStyle(el).animationName === 'none'"
                )
                with page.expect_response(
                    lambda response: response.url.endswith("/api/clock-off/override")
                    and response.request.method == "POST"
                ):
                    page.get_by_role("button", name="30 minutes", exact=True).click()
                expect(page.locator("#clock-off-status-title")).to_have_text("Clock-Off is paused")
                expect(page.locator("#clock-off-status-detail")).to_contain_text("Until")
                expect(page.get_by_role("button", name="End override", exact=True)).to_be_visible()
                with page.expect_response(
                    lambda response: response.url.endswith("/api/clock-off/override")
                    and response.request.method == "DELETE"
                ):
                    page.get_by_role("button", name="End override", exact=True).click()
                expect(page.locator("#clock-off-status-title")).to_have_text(
                    "Save your next step before finishing"
                )
                page.get_by_role("button", name="Settings", exact=True).click()
                with page.expect_response(prefs_put) as cleared:
                    page.locator("#clock-off-enabled").uncheck()
                assert cleared.value.ok
                page.reload()
                expect(page.locator("#now-view")).to_be_visible()
                expect(page.locator("#clock-off-status")).to_be_hidden()
                expect(reminder).to_be_visible()
                # My work folds the same reminder into one quiet "Needs you" line.
                page.get_by_role("button", name="My work", exact=True).click()
                expect(page.locator("#needs-you-summary")).to_have_text("1 thing needs a quick look")
                expect(page.locator("#needs-you-body")).to_be_hidden()
                page.locator("#btn-toggle-needs").click()
                expect(page.locator("#btn-toggle-needs")).to_have_attribute("aria-expanded", "true")
                expect(page.locator("#reminder-banner .need")).to_contain_text("Stretch, then open the draft")
                page.screenshot(path=str(screenshots / "my-work-needs-you.png"), full_page=True)
                # A restored Progress tab loads the overview before the user visits Now.
                page.get_by_role("button", name="Progress", exact=True).click()
                page.reload()
                expect(page.locator(_PROGRESS_VIEW)).to_be_visible()
                expect(page.locator("#reminder-banner .need")).to_have_count(1)
                page.get_by_role("button", name="Now", exact=True).click()
                expect(reminder).to_be_visible()
                reminder.get_by_role("button", name="Snooze 1 hour", exact=True).click()
                expect(page.locator("#now-checks")).not_to_contain_text("Stretch, then open the draft")
                page.get_by_role("button", name="Choose a task", exact=True).click()
                expect(page.locator("#work-view")).to_be_visible()
                page.locator('#project-list button.proj[data-slug="my-website"]').click()
                expect(page.locator("#work-title")).to_have_text("Personal website")
                # Each row opens the reader; there is no separate Read notes button.
                notes_trigger = page.locator("#threads .thread").first
                expect(notes_trigger.locator(".thread-title")).to_be_visible()
                notes_trigger.click()
                expect(page.locator("#notes-reader")).to_be_visible()
                expect(notes_trigger).to_have_attribute("aria-expanded", "true")
                expect(page.locator("#notes-reader-meta")).to_contain_text("Personal website")
                expect(page.locator("#btn-notes-focus")).to_be_visible()
                expect(page.locator("#btn-notes-done")).to_be_visible()
                page.locator("#notes-reader-menu > summary").click()
                expect(page.locator("#btn-notes-copy")).to_be_visible()
                expect(page.locator("#btn-notes-summarise")).to_be_hidden()  # AI helpers are off
                page.keyboard.press("Escape")
                expect(page.locator("#notes-reader-menu > summary")).to_be_focused()
                expect(page.locator("#notes-reader")).to_be_visible()
                expect(page.locator("#work-view .layout")).to_have_class(re.compile(r"notes-docked"))
                reader_box = page.locator("#notes-reader").bounding_box()
                assert reader_box and reader_box["y"] + reader_box["height"] <= page.viewport_size["height"]
                page.screenshot(path=str(screenshots / "notes-reader-docked.png"), full_page=True)
                page.locator("#btn-notes-expand").click()
                expect(page.locator("#work-view .layout")).to_have_class(re.compile(r"notes-expanded"))
                reader_box = page.locator("#notes-reader").bounding_box()
                assert reader_box and reader_box["y"] + reader_box["height"] <= page.viewport_size["height"]
                page.screenshot(path=str(screenshots / "notes-reader-expanded.png"), full_page=True)
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert page.locator("#notes-reader").evaluate("el => el.scrollWidth <= el.clientWidth")
                assert page.locator("#notes-reader-body").evaluate("el => el.scrollWidth <= el.clientWidth")
                page.screenshot(path=str(screenshots / "notes-reader-mobile.png"), full_page=True)
                if reader_qa_only:
                    browser.close()
                    print("PASS: Notes reader docked, expanded, and mobile layout; no JS errors")
                    print(f"Screenshots: {screenshots}")
                    return
                page.set_viewport_size({"width": 1440, "height": 1080})
                page.locator("#btn-notes-expand").click()
                expect(page.locator("#work-view .layout")).to_have_class(re.compile(r"notes-docked"))
                page.keyboard.press("Escape")
                expect(page.locator("#notes-reader")).to_be_hidden()
                expect(notes_trigger).to_be_focused()
                notes_trigger.click()
                page.locator("#btn-notes-focus").click()
                expect(page.locator("#now-view")).to_be_visible()
                notes = page.locator("#next-card .progress-details")
                assert notes.evaluate("el => !el.open")
                notes.locator(":scope > summary").click()
                expect(notes.locator(":scope > .markdown-body")).to_contain_text("Personal website")
                expect(page.locator("#next-card script")).to_have_count(0)
                expect(page.locator("#focus-meta")).to_contain_text("last touched")
                page.get_by_role("button", name="Start this step", exact=True).click()
                expect(page.locator("#focus-eyebrow")).to_have_text("You’re on it")
                expect(page.locator("#focus-mode-row")).to_be_visible()
                page.screenshot(path=str(screenshots / "now-working.png"), full_page=True)
                page.locator("#focus-menu > summary").click()
                expect(page.locator("#btn-menu-done")).to_be_hidden()
                page.screenshot(path=str(screenshots / "now-menu.png"), full_page=True)
                page.keyboard.press("Escape")
                expect(page.locator("#focus-menu > summary")).to_be_focused()
                page.get_by_role("button", name="Pause and leave a note", exact=True).click()
                expect(page.locator("#pause-step")).to_be_focused()
                page.screenshot(path=str(screenshots / "now-pausing.png"), full_page=True)
                page.keyboard.press("Escape")
                expect(page.locator("#pause-form")).to_have_count(0)
                expect(page.get_by_role("button", name="Pause and leave a note", exact=True)).to_be_focused()
                page.get_by_role("button", name="Pause and leave a note", exact=True).click()
                page.locator("#pause-step").fill("Open the **photo folder**")
                # A live refresh mid-note must not wipe what was typed.
                page.evaluate("import('/ui/js/now.js').then((m) => m.renderFocus())")
                expect(page.locator("#pause-step")).to_have_value("Open the **photo folder**")
                expect(page.locator("#pause-step")).to_be_focused()
                page.get_by_role("button", name="Save and pause", exact=True).click()
                expect(page.locator("#pause-form")).to_have_count(0)
                expect(page.locator("#next-card .resume-step strong")).to_have_text("photo folder")
                page.reload()
                expect(page.get_by_role("button", name="Resume", exact=True)).to_be_visible()
                expect(page.locator("#focus-eyebrow")).to_have_text("Welcome back")
                # A concrete cue stays quiet, and pause is still available.
                page.get_by_role("button", name="Resume", exact=True).click()
                page.get_by_role("button", name="Pause and leave a note", exact=True).click()
                expect(page.locator("#pause-cue")).to_be_hidden()
                expect(page.get_by_role("button", name="Save and pause", exact=True)).to_be_enabled()
                page.get_by_role("button", name="Save and pause", exact=True).click()
                expect(page.get_by_role("button", name="Resume", exact=True)).to_be_visible()
                page.get_by_role("button", name="Save a thought", exact=True).click()
                page.locator("#capture-summary").fill("Open the draft and add one sentence")
                page.get_by_role("button", name="Save thought", exact=True).click()
                expect(page.locator("#capture-dialog")).to_be_hidden()
                expect(page.locator("#now-view")).to_be_visible()
                page.get_by_role("button", name="My work", exact=True).click()
                page.get_by_role("button", name="All projects", exact=True).click()
                expect(page.locator("#threads")).to_contain_text("Open the draft")
                page.locator("#thread-search").fill("no matches")
                expect(page.locator("#threads")).to_contain_text("No matches")
                page.locator("#thread-search").fill("")
                page.get_by_role("button", name="Now", exact=True).click()
                page.get_by_role("button", name="Settings", exact=True).click()
                page.locator("#rewards-enabled").check()
                page.locator("#daily-goal").select_option("3")
                # Appearance has no Save button; the time zone saves on change.
                expect(page.locator("#btn-save-settings")).to_have_count(0)
                # Re-pick the current zone so the daily counts below stay the same.
                page.locator("#timezone").select_option(page.locator("#timezone").input_value())
                expect(page.locator("#toast-host")).to_contain_text("Time zone saved")
                page.get_by_role("button", name="Now", exact=True).click()
                page.locator("#focus-menu > summary").click()
                page.locator("#focus-menu").get_by_role("button", name="Mark step done", exact=True).click()
                expect(page.get_by_role("button", name="Choose a task", exact=True)).to_be_visible()
                page.get_by_role("button", name="Progress", exact=True).click()
                expect(page.locator("#reward-level")).to_contain_text("30 XP")
                expect(page.locator("#goal-count")).to_have_text("3 of 3 small wins.")
                expect(page.locator("#chart .col")).to_have_count(14)
                page.get_by_text("Show as a table", exact=True).click()
                expect(page.locator("#chart-table-body tr")).to_have_count(14)
                # Check fixtures in one browser turn so live refresh cannot replace them mid-check.
                page.evaluate("""async () => {
                    const { renderStats } = await import('/ui/js/progress.js');
                    const { state } = await import('/ui/js/state.js');
                    const overview = state.overviewCache;
                    const el = id => document.getElementById(id);
                    const check = (ok, message) => { if (!ok) throw new Error(message); };
                    const series = Array.from({ length: 14 }, (_, i) => ({
                        date: `2026-10-${18 + i}`, added: i === 1 ? 2 : 0,
                        finished: i === 13 ? 5 : i === 6 ? 1 : 0,
                    }));
                    const clearCalendarMonth = () => renderStats({
                        ...overview,
                        insights: { ...overview.insights, completion_days: [] },
                    });
                    try {
                        renderStats({ ...overview, added_vs_finished: series });
                        check(el('activity-finished').textContent === '6', 'Finished total');
                        check(el('activity-added').textContent === '2', 'Added total');
                        check(el('activity-days').textContent === '3', 'Active days');
                        check(document.querySelectorAll('.rhythm-day').length === 14, 'Day strip');
                        check(document.querySelectorAll('.rhythm-day.is-active').length === 3, 'Active strip');
                        check(el('chart-scale').textContent === '630', 'Whole-count scale');
                        check(el('chart-table-body').lastElementChild.lastElementChild.textContent === '5', 'Table count');
                        const day = el('chart').lastElementChild;
                        check(day.querySelector('.done').style.height === '83.3%', 'Shared scale');
                        day.focus();
                        check(!el('chart-day-tip').hidden && el('chart-day-tip').textContent.includes('5 finished'), 'Keyboard details');
                        renderStats({ ...overview, added_vs_finished: series.map(d => ({ ...d, added: 0, finished: 0 })) });
                        check(!el('chart-empty').hidden && el('chart-wrap').hidden, 'Quiet period');
                        for (const id of ['activity-finished', 'activity-added', 'activity-days']) {
                            check(el(id).textContent === '0', `Reset ${id}`);
                        }
                        check(el('chart-day-tip').hidden, 'Hide stale tooltip');
                        check(el('chart-table-body').children.length === 0, 'Clear stale table');
                        renderStats({ ...overview, added_vs_finished: [] });
                        check(!el('chart-empty').hidden, 'Missing series');
                        check(el('activity-range').textContent.includes('at your pace'), 'Missing dates');
                        const completionDays = Array.from({ length: 78 }, (_, i) => ({
                            date: new Date(Date.UTC(2026, 7, 17 + i)).toISOString().slice(0, 10),
                            completed: [0, 1, 2, 4, 8][i] || 0,
                        }));
                        const calendarOverview = { ...overview, insights: { ...overview.insights,
                            completion_days: completionDays, as_of: '2026-11-02', timezone: 'UTC' } };
                        // Reset retained month key so fixture months overlapping wall-clock dates start on latest.
                        clearCalendarMonth();
                        renderStats(calendarOverview);
                        const grid = el('completion-calendar-days');
                        check(grid.children.length === 78, 'Twelve-week calendar');
                        check([...grid.children].slice(0, 5).map(d => d.dataset.level).join('') === '01234', 'Intensity boundaries');
                        check(el('completion-calendar-summary').textContent.includes('15 recorded completions'), 'Calendar total');
                        check(el('completion-calendar-table').children.length === 2, 'Calendar table latest month');
                        check(el('completion-calendar-page-label').textContent.includes('2026'), 'Calendar table month label');
                        el('completion-calendar-prev').click();
                        check(el('completion-calendar-table').children.length === 31, 'Calendar table earlier month');
                        renderStats(calendarOverview);
                        check(el('completion-calendar-table').children.length === 31, 'Keep selected month after live refresh');
                        el('completion-calendar-next').click();
                        check(el('completion-calendar-table').children.length === 2, 'Calendar table later month');
                        grid.children[1].focus();
                        check(el('completion-day-details').textContent.includes('1 recorded completion.'), 'Exact day count');
                        grid.children[1].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
                        check(document.activeElement === grid.children[8], 'Move one week with arrow key');
                        renderStats(calendarOverview);
                        check(document.activeElement === grid.children[8], 'Keep focus after live refresh');
                        check(grid.querySelectorAll('[tabindex="0"]').length === 1, 'One keyboard entry point');
                        renderStats({ ...calendarOverview, insights: { ...calendarOverview.insights,
                            completion_days: completionDays.map(d => ({ ...d, completed: 0 })) } });
                        check([...grid.children].every(d => d.dataset.level === '0'), 'Neutral quiet days');
                        check(el('completion-calendar-summary').textContent.includes('No recorded completions'), 'Calm empty calendar');
                    } finally {
                        clearCalendarMonth();
                        renderStats(overview);
                    }
                }""")
                calendar_days = page.locator("#completion-calendar-days .calendar-day")
                calendar_days.last.focus()
                page.keyboard.press("Home")
                expect(calendar_days.first).to_be_focused()
                page.keyboard.press("ArrowRight")
                expect(calendar_days.nth(7)).to_be_focused()
                page.keyboard.press("End")
                expect(calendar_days.last).to_be_focused()
                calendar_days.first.click()
                expect(page.locator("#completion-day-details")).to_contain_text("recorded")
                page.get_by_text("Show calendar as a table", exact=True).click()
                latest_month_rows = page.evaluate(
                    """() => {
                        const days = [...document.querySelectorAll('#completion-calendar-days .calendar-day')];
                        const key = days.at(-1)?.dataset.date?.slice(0, 7);
                        return days.filter((day) => day.dataset.date.startsWith(key)).length;
                    }"""
                )
                expect(page.locator("#completion-calendar-table tr")).to_have_count(latest_month_rows)
                if calendar_days.count() > latest_month_rows:
                    latest_label = page.locator("#completion-calendar-page-label").inner_text()
                    page.locator("#completion-calendar-prev").click()
                    expect(page.locator("#completion-calendar-page-label")).not_to_have_text(latest_label)
                page.locator(_CALENDAR_SUMMARY).click()
                expect(page.locator(_CALENDAR_BODY)).to_be_hidden()
                page.reload()
                expect(page.locator(_PROGRESS_VIEW)).to_be_visible()
                expect(page.locator(_CALENDAR_BODY)).to_be_hidden()
                page.locator(_CALENDAR_SUMMARY).click()
                expect(page.locator(_CALENDAR_BODY)).to_be_visible()
                page.reload()
                expect(page.locator(_CALENDAR_BODY)).to_be_visible()
                expect(page.locator("#rank-name")).to_have_text("Seedling")
                expect(page.locator("#badges .earned")).to_have_count(1)
                page.get_by_role("button", name="Share progress", exact=True).click()
                expect(page.locator("#share-dialog")).to_be_visible()
                assert "30 XP" in page.locator("#share-text").input_value()
                assert "https://github.com/uniskela/adhd-hub" in page.locator("#share-text").input_value()
                assert base not in page.locator("#share-text").input_value()
                assert "my-website" not in page.locator("#share-text").input_value()
                assert "Write the first sentence" not in page.locator("#share-text").input_value()
                with page.expect_download() as download:
                    page.get_by_role("button", name="Download PNG", exact=True).click()
                download.value.save_as(str(screenshots / "progress-card.png"))
                assert (screenshots / "progress-card.png").read_bytes().startswith(b"\x89PNG")
                page.get_by_role("button", name="Copy text", exact=True).click()
                expect(page.locator("#share-msg")).to_contain_text(
                    re.compile(r"copied|Select and copy")
                )
                page.keyboard.press("Escape")
                expect(
                    page.get_by_role("button", name="Share progress", exact=True)
                ).to_be_focused()
                page.screenshot(path=str(screenshots / "progress-dark.png"), full_page=True)
                page.get_by_role("button", name="Settings", exact=True).click()
                expect(page.get_by_role("tab", name="Appearance", exact=True)).to_have_attribute(
                    "aria-selected", "true"
                )
                page.get_by_role("tab", name="Appearance", exact=True).focus()
                page.keyboard.press("ArrowRight")
                expect(page.get_by_role("tab", name="Account", exact=True)).to_be_focused()
                page.keyboard.press("End")
                expect(page.locator("#settings-data")).to_be_visible()
                page.keyboard.press("Home")
                expect(page.locator("#settings-preferences")).to_be_visible()
                with urlopen(base + "/api/health", timeout=10) as response:
                    installed_version = json.load(response)["version"]
                expect(page.locator("#app-version")).to_have_text("v" + installed_version)
                expect(page.locator("#repo-link")).to_have_attribute("href", "https://github.com/uniskela/adhd-hub")
                page.locator("#settings-preferences [data-theme-value=\"light\"]").click()
                expect(page.locator("html")).to_have_attribute("data-theme", "light")
                page.screenshot(path=str(screenshots / "settings-light.png"), full_page=True)
                page.locator("#settings-preferences [data-theme-value=\"dark\"]").click()
                page.get_by_role("tab", name="Coding agents", exact=True).click()
                expect(page.locator("#install-cmd")).to_be_visible()
                expect(page.get_by_role("button", name="Allow this computer", exact=True)).to_be_visible()
                page.get_by_role("tab", name="Remote access", exact=True).click()
                expect(page.locator("#mcp-url")).to_be_visible()
                page.get_by_role("tab", name="Phone alerts", exact=True).click()
                # Webhook and token live under Advanced.
                expect(page.locator("#oc_webhook_url")).to_be_hidden()
                page.locator("#settings-openclaw .setting-advanced > summary").click()
                page.locator("#oc_webhook_url").fill("http://openclaw:18789/hooks/wake")
                page.locator("#oc_token").fill("browser-smoke-secret")
                page.get_by_role("button", name="Save phone alerts", exact=True).click()
                expect(page.locator("#openclaw-msg")).to_contain_text("saved")
                expect(page.locator("#oc_token")).to_have_value("")
                expect(page.locator("#oc_token_status")).to_contain_text("saved")
                page.get_by_role("tab", name="AI helpers", exact=True).click()
                expect(page.locator("#ai_enabled")).to_be_attached()
                expect(page.locator("#btn-save-ai")).to_be_visible()
                expect(page.locator("#settings-preferences #ai_enabled")).to_have_count(0)
                expect(page.locator("#ai-backlog-setting")).to_be_visible()
                page.screenshot(path=str(screenshots / "settings-connections.png"), full_page=True)
                page.route(
                    "**/api/backlog/health",
                    lambda route: route.fulfill(json={"items": [{
                        "project_slug": "my-website",
                        "scan_id": "browser-fixture",
                        "summary": "Possible overlap affects 2 issues.",
                    }]}),
                    times=1,
                )
                page.get_by_role("tab", name="Issue sync", exact=True).click()
                expect(page.locator("#btn-backlog-open")).to_be_visible()
                health = page.locator("#backlog-health-rows")
                expect(health).to_contain_text("Possible overlap affects 2 issues.")
                health.get_by_role("button", name="Not now").click()
                expect(health).to_be_hidden()
                page.get_by_text("Project backlog policy", exact=True).click()
                picker = page.locator("#backlog-policy-project")
                expect(picker.locator('option[value="my-website"]')).to_be_attached()
                picker.select_option("my-website")
                editor = page.locator("#backlog-policy-json")
                expect(editor).to_be_visible()
                policy = json.loads(editor.input_value())
                policy["health"]["open_adhd_issue_threshold"] = 12
                editor.fill(json.dumps(policy))
                page.get_by_role("button", name="Save backlog policy").click()
                expect(page.locator("#confirm-dialog")).to_be_visible()
                page.locator("#backlog-operator-key").fill(env["ADHD_HUB_BACKLOG_OPERATOR_KEY"])
                page.locator("#confirm-yes").click()
                expect(page.locator("#backlog-policy-status")).to_contain_text("Policy saved")
                assert api_call("GET", "/projects/my-website/backlog-policy")["health"][
                    "open_adhd_issue_threshold"
                ] == 12
                page.locator("#btn-backlog-open").click()
                expect(page.locator("#backlog-view")).to_be_visible()
                expect(page.locator(_BACKLOG_WIZARD_FULL)).to_be_visible()
                expect(
                    page.locator(f'{_BACKLOG_WIZARD_FULL} [aria-current="step"]')
                ).to_contain_text(
                    "Overview"
                )
                expect(page.locator("#backlog-overview-body")).to_contain_text(
                    re.compile(r"Pick a project above|Choose a project|No scan yet|Backlog tools")
                )
                # Without a connected project/scan, Scan and Create plan stay disabled; wizard steps are keyboard-focusable.
                expect(page.locator("#btn-backlog-scan")).to_be_disabled()
                expect(page.locator("#btn-backlog-plan")).to_be_disabled()
                page.locator("#backlog-project").select_option("my-website")
                expect(page.locator("#btn-backlog-scan")).to_be_enabled()
                expect(page.locator("#btn-backlog-plan")).to_be_disabled()
                page.locator(f'{_BACKLOG_WIZARD_FULL} button[data-backlog-step="overview"]').focus()
                page.keyboard.press("Tab")
                expect(
                    page.locator(f'{_BACKLOG_WIZARD_FULL} button[data-backlog-step="scan"]')
                ).to_be_focused()
                page.get_by_role("button", name="History", exact=True).click()
                expect(page.locator('[data-backlog-panel="history"]')).to_be_visible()
                expect(page.locator("#backlog-history-body")).to_contain_text(
                    "No migrations recorded"
                )
                # Without a plan, approve stays disabled and quiet (no confirmation dialog).
                page.get_by_role("button", name="Confirm import", exact=True).click()
                expect(page.locator("#btn-backlog-approve-local")).to_be_visible()
                expect(page.locator("#btn-backlog-approve-local")).to_be_disabled()
                expect(page.locator("#confirm-dialog")).to_be_hidden()
                toast_close = page.locator("#toast-host .toast-close")
                if toast_close.count():
                    toast_close.first.click()
                page.screenshot(path=str(screenshots / "backlog-overview.png"), full_page=True)
                page.set_viewport_size({"width": 390, "height": 844})
                page.screenshot(path=str(screenshots / "backlog-mobile.png"), full_page=True)
                page.set_viewport_size({"width": 1440, "height": 1080})
                page.get_by_role("button", name="Now", exact=True).click()
                expect(page.locator("#now-view")).to_be_visible()
                expect(page.locator('.app-header [data-screen="backlog"]')).to_be_visible()

                page.get_by_role("button", name="Settings", exact=True).click()
                page.locator("#rewards-enabled").uncheck()
                page.get_by_role("button", name="Now", exact=True).click()
                page.reload()
                page.get_by_role("button", name="Progress", exact=True).click()
                expect(page.locator("#rewards-panel")).to_be_hidden()
                expect(page.locator("#btn-share-progress")).to_be_hidden()
                page.get_by_role("button", name="Turn them on in Settings", exact=True).click()
                expect(page.locator("#rewards-enabled")).to_be_focused()
                page.get_by_role("button", name="Now", exact=True).click()
                page.get_by_role("button", name="Help me choose", exact=True).click()
                suggested_title = page.locator("#suggestion h3").inner_text()
                page.get_by_role("button", name="Choose this", exact=True).click()
                expect(page.locator("#focus-title")).to_have_text(suggested_title)
                page.evaluate("localStorage.setItem(\"adhd_hub_theme\", \"light\")"); page.reload()
                page.screenshot(
                    path=str(screenshots / "dashboard-light.png"),
                    full_page=True,
                    animations="disabled",
                )
                page.evaluate("localStorage.setItem(\"adhd_hub_theme\", \"dark\")"); page.reload()
                page.screenshot(
                    path=str(screenshots / "dashboard-dark.png"),
                    full_page=True,
                    animations="disabled",
                )
                page.screenshot(
                    path=str(screenshots / "dashboard-dark-preview.png"), animations="disabled"
                )
                page.get_by_role("button", name="My work", exact=True).click()
                # Project editing lives beside the title and opens as a focused dialog.
                page.locator('#project-list button.proj[data-slug="my-website"]').click()
                expect(page.locator("#btn-edit-project")).to_be_visible()
                expect(page.locator("#btn-open-project-repo")).to_have_attribute(
                    "href", "https://github.com/example/my-website"
                )
                page.locator("#btn-edit-project").click()
                expect(page.locator("#project-dialog")).to_be_visible()
                expect(page.locator("#p_title")).to_be_visible()
                expect(page.locator("#p_repo_url")).to_have_value(
                    "https://github.com/example/my-website"
                )
                page.screenshot(path=str(screenshots / "project-edit-dialog.png"))
                page.locator("#btn-close-project").click()
                page.get_by_role("button", name="All projects", exact=True).click()
                expect(page.locator("#threads .thread-project").first).to_be_visible()
                expect(page.locator("#threads .thread-status").first).to_have_text("In focus")
                # Rows are calm: no per-row buttons; Focus on this lives in the reader.
                expect(page.locator("#threads .thread button")).to_have_count(0)
                page.screenshot(path=str(screenshots / "my-work-dense-list.png"), full_page=True)
                # Deliver project A after B; B must remain selected and editable.
                held = []

                def hold_project(route):
                    held.append((route, route.fetch()))

                page.route("**/api/projects/my-website", hold_project)
                page.locator('#project-list button.proj[data-slug="my-website"]').click()
                expect(page.locator("#work-title")).to_have_text("Loading project…")
                expect(page.locator("#btn-edit-project")).to_be_hidden()
                page.locator('#project-list button.proj[data-slug="learning"]').click()
                expect(page.locator("#work-title")).to_have_text("Learning corner")
                assert held
                with page.expect_response("**/api/projects/my-website") as delivered:
                    held[0][0].fulfill(response=held[0][1])
                delivered.value.body()
                page.evaluate(
                    "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
                )
                expect(page.locator("#work-title")).to_have_text("Learning corner")
                page.locator("#btn-edit-project").click()
                expect(page.locator("#p_slug")).to_have_value("learning")
                page.locator("#btn-close-project").click()
                page.unroute("**/api/projects/my-website", hold_project)
                page.route(
                    "**/api/projects/my-website",
                    lambda route: route.fulfill(
                        status=503,
                        content_type="application/json",
                        body='{"detail":"Temporary test failure"}',
                    ),
                )
                page.locator('#project-list button.proj[data-slug="my-website"]').click()
                expect(page.locator("#work-title")).to_have_text("Project unavailable")
                expect(page.locator("#btn-edit-project")).to_be_hidden()
                page.unroute("**/api/projects/my-website")
                # Error toasts stay until dismissed and sit over the mobile nav.
                toast_close = page.locator("#toast-host .toast-close")
                if toast_close.count():
                    toast_close.first.click()
                expect(page.locator("#toast-host .toast")).to_have_count(0)
                page.get_by_role("button", name="All projects", exact=True).click()
                page.get_by_role("button", name="Now", exact=True).click()
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(
                    path=str(screenshots / "dashboard-mobile.png"),
                    full_page=True,
                    animations="disabled",
                )
                page.get_by_role("button", name="My work", exact=True).click()
                # Phones keep the project list in a drawer.
                page.locator("#btn-open-projects-drawer").click()
                page.locator('#project-list button.proj[data-slug="my-website"]').click()
                # On phones the row opens the reader as a full sheet.
                mobile_notes_trigger = page.locator("#threads .thread").first
                mobile_notes_trigger.click()
                expect(page.locator("#notes-reader")).to_be_visible()
                expect(page.locator("#notes-reader-meta")).to_contain_text("Personal website")
                expect(page.locator("#btn-notes-expand")).to_be_hidden()
                assert page.locator("#notes-reader").evaluate("el => el.scrollWidth <= el.clientWidth")
                assert page.locator("#notes-reader-body").evaluate("el => el.scrollWidth <= el.clientWidth")
                page.screenshot(path=str(screenshots / "notes-reader-mobile.png"), full_page=True)
                page.locator("#btn-notes-close").click()
                # Focus returns to the row the reader was opened from.
                expect(mobile_notes_trigger).to_be_focused()
                page.get_by_role("button", name="Now", exact=True).click()
                page.get_by_role("button", name="Settings", exact=True).click()
                for name in [
                    "Appearance",
                    "Account",
                    "Coding agents",
                    "Remote access",
                    "Phone alerts",
                    "Issue sync",
                    "AI helpers",
                    "Your data",
                ]:
                    page.get_by_role("tab", name=name, exact=True).click()
                    assert page.locator("#settings-view").evaluate(
                        "el => el.scrollWidth <= el.clientWidth"
                    )
                    expect(page.locator("#btn-settings-index-back")).to_be_in_viewport()
                    page.locator("#btn-settings-index-back").click()
                page.get_by_role("tab", name="Appearance", exact=True).click()
                page.locator("#rewards-enabled").check()
                page.set_viewport_size({"width": 320, "height": 700})
                page.locator("#clock-off-enabled").check()
                expect(page.locator("#clock-off-fields")).to_be_visible()
                assert page.locator("#settings-view").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                assert page.locator(".day-picks").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                assert page.locator("#clock-off-time").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                page.screenshot(path=str(screenshots / "settings-mobile.png"), full_page=True)
                with page.expect_response(
                    lambda response: "/api/prefs" in response.url and response.request.method == "PUT"
                ):
                    page.locator("#clock-off-enabled").uncheck()
                page.set_viewport_size({"width": 390, "height": 844})
                page.get_by_role("button", name="Now", exact=True).click()
                seed(
                    "/threads",
                    {
                        "summary": "Finish the homepage intro",
                        "project_slug": "my-website",
                        "status": "open",
                        "source_tool": "web",
                        "resume_step": "Continue later",
                        "focus": "Open service.py and run pytest",
                        "goal": "Ship the homepage",
                    },
                )
                page.get_by_role("button", name="My work", exact=True).click()
                page.locator("#btn-open-projects-drawer").click()
                page.locator('#project-list button.proj[data-slug="my-website"]').click()
                page.locator("#thread-search").fill("homepage intro")
                vague_row = page.locator("#threads .thread", has_text="Finish the homepage intro")
                expect(vague_row).to_be_visible()
                expect(vague_row.locator(".thread-scan")).to_contain_text("Open service.py")
                expect(vague_row.locator(".thread-scan")).not_to_contain_text("Continue later")
                vague_row.click()
                page.locator("#btn-notes-focus").click()
                expect(page.locator("#now-view")).to_be_visible()
                expect(page.locator("#next-card .resume-step")).to_have_count(0)
                page.get_by_role("button", name="Start this step", exact=True).click()
                page.get_by_role("button", name="Pause and leave a note", exact=True).click()
                expect(page.locator("#pause-cue-hint")).to_be_visible()
                expect(page.locator("#pause-cue-hint")).not_to_have_attribute("role", "alert")
                expect(page.get_by_role("button", name="Use Focus", exact=True)).to_be_visible()
                expect(page.get_by_role("button", name="Save and pause", exact=True)).to_be_enabled()
                page.locator("#focus-menu > summary").click()
                expect(page.locator("#btn-menu-done")).to_be_enabled()
                page.locator("#focus-menu > summary").click()
                assert page.locator("#pause-form").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                page.get_by_role("button", name="Use Focus", exact=True).click()
                expect(page.locator("#pause-step")).to_have_value("Open service.py and run pytest")
                expect(page.locator("#pause-cue-hint")).to_be_hidden()
                expect(page.locator("#pause-form")).to_be_visible()
                page.get_by_role("button", name="Undo", exact=True).click()
                expect(page.locator("#pause-step")).to_have_value("Continue later")
                page.locator("#pause-step").fill("Open service.py, then run pytest")
                expect(page.locator("#pause-cue")).to_be_hidden()
                page.locator("#pause-step").fill("Continue later")
                page.get_by_role("button", name="Save and pause", exact=True).click()
                expect(page.locator("#pause-form")).to_have_count(0)
                expect(page.get_by_role("button", name="Resume", exact=True)).to_be_visible()
                page.get_by_role("button", name="Progress", exact=True).click()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=str(screenshots / "progress-mobile.png"), full_page=True)
                page.get_by_role("button", name="Settings", exact=True).click()
                page.get_by_role("tab", name="Account", exact=True).click()
                page.get_by_role("button", name="Log out", exact=True).click()
                page.reload()
                expect(page.locator("#login-gate")).to_be_visible()
                # Denied storage must not prevent password sign-in or theme changes.
                isolated = browser.new_context(color_scheme="dark")
                blocked = isolated.new_page()
                blocked.on("pageerror", lambda error: errors.append(str(error)))
                blocked.add_init_script("""Object.defineProperty(window, 'localStorage', {
                    get() { throw new DOMException('Storage denied', 'SecurityError'); }
                });""")
                blocked.goto(base + "/ui")
                expect(blocked.locator("#login-gate")).to_be_visible()
                expect(blocked.locator("html")).to_have_attribute("data-theme", "dark")
                blocked.locator("#login-token").fill(password)
                blocked.get_by_role("button", name="Sign in", exact=True).click()
                expect(blocked.locator("#app-shell")).to_be_visible()
                expect(blocked.locator("#now-view")).to_be_visible()
                # Header cycle: System → Light → Dark → System (starts at System).
                blocked.locator("#appearance-menu").click()
                expect(blocked.locator("html")).to_have_attribute("data-theme", "light")
                expect(blocked.locator("#appearance-menu")).to_contain_text("Light")
                blocked.get_by_role("button", name="Settings", exact=True).click()
                blocked.locator("#rewards-enabled").uncheck()
                blocked.keyboard.press("Escape")
                expect(blocked.locator("#rewards-panel")).to_be_hidden()
                blocked.get_by_role("button", name="Progress", exact=True).click()
                blocked.locator(_CALENDAR_SUMMARY).click()
                expect(blocked.locator(_CALENDAR_BODY)).to_be_hidden()
                blocked.locator(_CALENDAR_SUMMARY).click()
                expect(blocked.locator(_CALENDAR_BODY)).to_be_visible()
                isolated.close()
                assert not errors, errors
                browser.close()
                print(
                    "PASS: password setup/login, themes/system preference, rewards, Now/My work/Progress/Backlog, Markdown, pause/resume, capture, search, mobile, settings tabs/keyboard/close, ranks/badges, PNG download, private share text, logout, delayed requests, denied storage; no JS errors"
                )
                print(f"Screenshots: {screenshots}")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
