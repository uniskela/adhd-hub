"""Node smoke: backlog confirmation binding, AI terminal states, PWA module network-first."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "js" / "backlog_safety_smoke.mjs"


def test_backlog_safety_smoke() -> None:
    proc = subprocess.run(
        ["node", str(FIXTURE)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "backlog_safety_smoke: ok" in proc.stdout
