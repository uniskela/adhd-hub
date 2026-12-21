import re
from pathlib import Path

from fastapi.testclient import TestClient

from adhd_hub.app import create_app
from adhd_hub.config import Settings


def test_pwa_manifest_and_service_worker(tmp_path: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path, auth_token="secret"))) as client:
        manifest = client.get("/ui/manifest.webmanifest")
        assert manifest.status_code == 200
        assert manifest.headers["content-type"].startswith("application/manifest+json")
        body = manifest.json()
        assert body["name"] == "ADHD Progress Hub"
        assert body["start_url"] == "/ui/"
        assert any(icon["src"].endswith("icon-192.png") for icon in body["icons"])
        share = body["share_target"]
        assert share["action"] == "/ui/?share=1"
        assert share["method"] == "GET"
        assert share["params"]["text"] == "text"

        sw = client.get("/ui/sw.js")
        assert sw.status_code == 200
        assert sw.headers.get("service-worker-allowed") == "/ui/"
        cache = re.search(r'CACHE = "adhd-hub-shell-v(\d+)"', sw.text)
        assert cache and int(cache[1]) >= 62
        assert "/ui/js/auth.js" in sw.text
        assert "/ui/js/backlog-core.js" in sw.text
        assert "/ui/js/backlog.js" in sw.text
        assert "SKIP_WAITING" in sw.text
        assert "self.skipWaiting()" in sw.text
        # Updates wait for an explicit Refresh toast — do not auto-activate on install.
        assert "then(() => self.skipWaiting())" not in sw.text
        assert 'endsWith(".mjs")' in sw.text
        assert "/ui/js/boot.js" in sw.text
        assert "/ui/js/help.js" in sw.text
        assert "/ui/js/forge-jobs.js" in sw.text
        assert "/ui/js/sync-health.js" in sw.text
        assert "/ui/js/live.js" in sw.text
        assert "/ui/js/pwa-update.js" in sw.text
        assert '"/ui/app.css"' in sw.text or "/ui/app.css" in sw.text

        slashless = client.get("/ui", follow_redirects=False)
        assert slashless.status_code == 301
        assert slashless.headers["location"].endswith("/ui/")

        icon = client.get("/ui/brand/icon-192.png")
        assert icon.status_code == 200
        assert icon.headers["content-type"].startswith("image/png")

        home = client.get("/ui/")
        assert home.status_code == 200
        assert b'type="module" src="/ui/js/boot.js"' in home.content
        assert b'src="/ui/app.js"' not in home.content
        assert b'<script src="/ui/app.js"' not in home.content
        assert b'id="chart-summary"' in home.content
        assert b'aria-live="polite"' in home.content
        assert b"<title>ADHD Progress Hub</title>" in home.content
        assert b'id="chart-day-tip"' in home.content
        assert b'name="mobile-web-app-capable"' in home.content
        assert b'name="apple-mobile-web-app-capable"' in home.content
        assert b'id="notes-reader"' in home.content
        assert b'id="work-title-mobile"' in home.content
        assert b'id="thread-search"' in home.content
        assert b'id="project-menu"' in home.content
        assert b'id="needs-you"' in home.content
        assert b'id="btn-notes-focus"' in home.content
        assert b'id="btn-notes-done"' in home.content
        assert b'id="notes-reader-menu"' in home.content
        assert b'id="btn-notes-expand"' in home.content
        assert b'id="btn-notes-close"' in home.content
        assert b'data-theme-cycle' in home.content
        assert b"appearance-popover" not in home.content
        assert b'data-theme-cycle-label' in home.content

        root = client.get("/")
        assert root.json()["ui"] == "/ui/"

        boot = client.get("/ui/js/boot.js")
        assert boot.status_code == 200
        assert boot.headers.get("cache-control") == "no-cache"
        assert "export async function loadAll" in boot.text or "loadAll" in boot.text
        assert "registerPwaUpdates" in boot.text
        assert "pwa-update.js" in boot.text
        assert "updateViaCache" in client.get("/ui/js/pwa-update.js").text
        assert "SKIP_WAITING" in client.get("/ui/js/pwa-update.js").text
        assert "A newer Hub is ready." in client.get("/ui/js/pwa-update.js").text
        assert "toast-action" in client.get("/ui/app.css").text
        assert "_toastSetAction" in client.get("/ui/js/state.js").text
        assert 'cache: "no-cache"' in client.get("/ui/sw.js").text
        assert client.get("/ui/sw.js").headers.get("cache-control") == "no-cache"
        settings = client.get("/ui/js/settings.js")
        assert settings.status_code == 200
        assert settings.headers.get("cache-control") == "no-cache"
        assert "refreshCliSessionHealth" in settings.text
        assert "refreshCliSessionHealth" in boot.text

        for name in (
            "state.js",
            "dom.js",
            "api.js",
            "auth.js",
            "theme.js",
            "accent.js",
            "screens.js",
            "now.js",
            "share-capture.mjs",
            "return-density.mjs",
            "thread-title.mjs",
            "text-limit.mjs",
            "return-cue.mjs",
            "clock-off.mjs",
            "clock-off.js",
            "work.js",
            "overlap.js",
            "overlap-review.mjs",
            "progress.js",
            "settings.js",
            "forge-jobs.js",
            "sync-health.js",
            "live.js",
            "help.js",
            "load.js",
            "boot.js",
            "backlog-core.js",
            "backlog.js",
            "pwa-update.js",
        ):
            res = client.get(f"/ui/js/{name}")
            assert res.status_code == 200, name
            assert res.headers.get("cache-control") == "no-cache", name

        assert client.get("/ui/js/not-a-module.js").status_code == 404
        assert client.get("/ui/js/capture.js").status_code == 404

        legacy = client.get("/ui/app.js", follow_redirects=False)
        assert legacy.status_code in (307, 302)
        assert legacy.headers["location"].endswith("/ui/js/boot.js")


def test_every_relative_ui_import_is_served_and_precached(tmp_path: Path):
    """A new ES module imported by the UI must be allowlisted, served and precached."""
    from adhd_hub.ui import JS_DIR, UI_JS_MODULES

    sw = (JS_DIR.parent / "sw.js").read_text(encoding="utf-8")
    pattern = re.compile(r"""(?:from|import)\s*\(?\s*['"]\./([\w.-]+\.m?js)['"]""")
    imported: set[str] = set()
    for source in [*JS_DIR.glob("*.js"), *JS_DIR.glob("*.mjs")]:
        imported.update(pattern.findall(source.read_text(encoding="utf-8")))
    assert "text-limit.mjs" in imported
    with TestClient(create_app(Settings(data_dir=tmp_path, auth_token="secret"))) as client:
        for name in sorted(imported):
            assert (JS_DIR / name).is_file(), name
            assert name in UI_JS_MODULES, f"{name} missing from UI_JS_MODULES"
            assert f'"/ui/js/{name}"' in sw, f"{name} missing from sw.js PRECACHE"
            assert client.get(f"/ui/js/{name}").status_code == 200, name
