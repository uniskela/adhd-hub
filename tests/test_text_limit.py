"""Save-a-thought title clipping must not split UTF-16 surrogate pairs."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "js" / "text_limit_smoke.mjs"
NOW_JS = ROOT / "src" / "adhd_hub" / "ui" / "js" / "now.js"


def test_text_limit_smoke() -> None:
    assert FIXTURE.is_file()
    proc = subprocess.run(
        ["node", str(FIXTURE)],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "text_limit_smoke: ok" in proc.stdout


def test_capture_title_uses_clip_helper() -> None:
    source = NOW_JS.read_text(encoding="utf-8")
    assert "clipUtf16(summary, 80)" in source
    assert "summary.slice(0, 80)" not in source
