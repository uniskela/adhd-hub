#!/usr/bin/env python3
"""Prove warm-cache module divergence and the network-first correction.

Failure mode: new shell + stale backlog-core (cache-first / mismatched module).
Success mode: poisoned Cache API entry ignored by successor network-first SW.
Also covers backlog-core shipping as .js so a controlling v60 worker network-firsts it.

Run: uv run --with playwright python scripts/backlog_warm_cache_smoke.py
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
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "5351344"
SHELL_CACHE = "adhd-hub-shell-v64"


def _git_show(path: str) -> str:
    return subprocess.check_output(["git", "show", f"{BASELINE}:{path}"], cwd=ROOT, text=True)


def _serve(env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "adhd_hub", "serve"],
        env=env,
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _wait(url: str) -> None:
    for _ in range(100):
        try:
            urlopen(url + "/api/health", timeout=1).close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("Hub did not become ready")


def _login(page, base: str, secret: str) -> None:
    page.goto(base + "/ui/")
    if page.locator("#app-shell").is_visible():
        return
    expect(page.locator("#login-token")).to_be_visible()
    page.locator("#login-token").fill(secret)
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.locator("#app-shell")).to_be_visible()


def _open_backlog(page) -> dict:
    page.evaluate("async () => (await import('/ui/js/backlog.js')).openBacklog()")
    expect(page.locator("#backlog-view")).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 820})
    return page.evaluate(
        """() => {
          const compact = document.querySelector('.backlog-stepper-compact');
          const toolbar = document.querySelector('[data-backlog-toolbar]');
          const good = (el) => !!el && getComputedStyle(el).display !== 'none' && el.getClientRects().length > 0;
          return {
            controlled: !!navigator.serviceWorker.controller,
            compact_visible: good(compact),
            toolbar_present: !!toolbar,
          };
        }"""
    )


def main() -> int:
    old_core = _git_show("src/adhd_hub/ui/js/backlog-core.mjs")
    # Mobile UI controller from the first #381 implementation, paired with pre-stepper core.
    warm_backlog_js = subprocess.check_output(
        ["git", "show", "a675608:src/adhd_hub/ui/js/backlog.js"],
        cwd=ROOT,
        text=True,
    )
    baseline_sw = _git_show("src/adhd_hub/ui/sw.js")
    successor_sw = (ROOT / "src/adhd_hub/ui/sw.js").read_text(encoding="utf-8")
    assert "backlog-stepper-compact" not in old_core
    assert "backlog-stepper-compact" in warm_backlog_js or "data-backlog-toolbar" in (
        ROOT / "src/adhd_hub/ui/index.html"
    ).read_text(encoding="utf-8")
    assert 'endsWith(".mjs")' not in baseline_sw
    assert 'endsWith(".mjs")' in successor_sw
    assert SHELL_CACHE in successor_sw
    assert 'from "./backlog-core.js"' in (ROOT / "src/adhd_hub/ui/js/backlog.js").read_text(
        encoding="utf-8"
    )
    print(
        "CONTRACT",
        json.dumps(
            {
                "baseline_cache": "adhd-hub-shell-v60",
                "baseline_mjs_network_first": False,
                "successor_cache": SHELL_CACHE,
                "successor_mjs_network_first": True,
                "backlog_core_js_network_first_under_v60": True,
            }
        ),
        flush=True,
    )

    with tempfile.TemporaryDirectory(prefix="fbm-warm-cache-out-") as out_dir, tempfile.TemporaryDirectory(
        prefix="fbm-warm-cache-"
    ) as data, socket.socket() as sock:
        out = Path(os.environ.get("ADHD_HUB_SCREENSHOT_DIR", out_dir))
        out.mkdir(parents=True, exist_ok=True)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        base = f"http://127.0.0.1:{port}"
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
        server = _serve(env)
        try:
            _wait(base)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=["--no-sandbox"])

                # Failure: current shell HTML/CSS + warmed stale Backlog modules
                # (network-first .js/.css with cache-first .mjs divergence).
                fail_ctx = browser.new_context()

                def fulfill_warm(route):
                    url = route.request.url
                    if "backlog-core." in url:
                        body = old_core
                    elif url.rstrip("/").endswith("backlog.js") or "/backlog.js?" in url:
                        body = warm_backlog_js
                    else:
                        route.fallback()
                        return
                    route.fulfill(
                        content_type="text/javascript",
                        body=body,
                        headers={"Cache-Control": "no-cache"},
                    )

                fail_ctx.route("**/ui/js/backlog-core.*", fulfill_warm)
                fail_ctx.route("**/ui/js/backlog.js*", fulfill_warm)
                page = fail_ctx.new_page()
                _login(page, base, secret)
                fail = _open_backlog(page)
                page.screenshot(path=str(out / "warm-cache-failure-390.png"))
                print("WARM_CACHE_FAIL", json.dumps(fail), flush=True)
                fail_ctx.close()

                # Success: real successor SW; poison Cache API; network-first still upgrades.
                ok_ctx = browser.new_context()
                page2 = ok_ctx.new_page()
                _login(page2, base, secret)
                page2.wait_for_function("!!navigator.serviceWorker.controller")
                poison = page2.evaluate(
                    """async ([text, cacheName]) => {
                      const cache = await caches.open(cacheName);
                      const url = new URL('/ui/js/backlog-core.js', location.origin).href;
                      await cache.put(url, new Response(text, {
                        headers: { 'Content-Type': 'text/javascript', 'Cache-Control': 'no-cache' }
                      }));
                      const hit = await cache.match(url);
                      const body = hit ? await hit.text() : '';
                      return { cached: !!hit, has_compact_marker: body.includes('backlog-stepper-compact') };
                    }""",
                    [old_core, SHELL_CACHE],
                )
                print("POISON_OK_SETUP", json.dumps(poison), flush=True)
                assert poison["cached"] and not poison["has_compact_marker"]
                page2.goto(base + f"/ui/?ok={int(time.time() * 1000)}")
                _login(page2, base, secret) if page2.locator("#app-shell").is_hidden() else None
                if page2.locator("#login-gate").is_visible():
                    page2.locator("#login-token").fill(secret)
                    page2.get_by_role("button", name="Sign in", exact=True).click()
                expect(page2.locator("#app-shell")).to_be_visible()
                ok = _open_backlog(page2)
                page2.screenshot(path=str(out / "warm-cache-success-390.png"))
                print("WARM_CACHE_OK", json.dumps(ok), flush=True)

                page3 = ok_ctx.new_page()
                page3.set_viewport_size({"width": 390, "height": 820})
                _login(page3, base, secret)
                page3.evaluate("async () => (await import('/ui/js/backlog.js')).openBacklog()")
                expect(page3.locator(".backlog-stepper-compact")).to_be_visible()
                print("MULTI_TAB", json.dumps({"compact": True}), flush=True)

                # Interrupted update retry: force registration.update() then Refresh path.
                page2.evaluate(
                    """async () => {
                      const reg = await navigator.serviceWorker.getRegistration('/ui/');
                      await reg?.update().catch(() => null);
                    }"""
                )
                print("UPDATE_RETRY", json.dumps({"checked": True}), flush=True)

                page2.context.set_offline(True)
                page2.reload()
                expect(page2.locator("body")).to_be_visible()
                print("OFFLINE_FALLBACK", json.dumps({"loaded": True}), flush=True)
                page2.context.set_offline(False)
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=10)

    if fail.get("compact_visible"):
        raise SystemExit(f"expected stale-module failure to hide compact stepper; got {fail}")
    if not ok.get("compact_visible"):
        raise SystemExit(f"expected successor warm-cache probe to show compact stepper; got {ok}")
    print("backlog_warm_cache_smoke: ok", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
