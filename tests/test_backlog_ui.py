"""UI contract for the Forge Backlog Manager web experience."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from adhd_hub.app import create_app
from adhd_hub.config import Settings

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "js" / "backlog_ui_smoke.mjs"


def test_backlog_ui_smoke() -> None:
    assert FIXTURE.is_file()
    proc = subprocess.run(
        ["node", str(FIXTURE)],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "backlog_ui_smoke: ok" in proc.stdout


def test_backlog_ui_assets_served(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", auth_token="secret", backlog_enabled=True)
    with TestClient(create_app(settings)) as client:
        for name in ("backlog-core.js", "backlog.js"):
            res = client.get(f"/ui/js/{name}")
            assert res.status_code == 200, name
            assert res.headers.get("cache-control") == "no-cache"
        page = client.get("/ui/")
        assert page.status_code == 200
        assert b'id="backlog-view"' in page.content
        assert b'data-screen="backlog"' in page.content
        assert b'id="backlog-project"' in page.content
        assert b'id="backlog-project-label"' in page.content
        sw = client.get("/ui/sw.js")
        assert sw.status_code == 200
        assert b"/ui/js/backlog-core.js" in sw.content
        assert b"/ui/js/backlog.js" in sw.content
        cfg = client.get("/api/ai/config", headers={"Authorization": "Bearer secret"})
        assert cfg.status_code == 200
        assert cfg.json().get("backlog_available") is True
