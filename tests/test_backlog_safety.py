"""Node smoke: backlog confirmation binding, AI terminal states, PWA module network-first."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "tests" / "js"


@pytest.mark.parametrize("name", ["backlog_safety_smoke", "backlog_manifest_smoke"])
def test_backlog_safety_smoke(name: str) -> None:
    proc = subprocess.run(
        ["node", str(JS / f"{name}.mjs")],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert f"{name}: ok" in proc.stdout
