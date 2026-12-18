"""Run the Node escape-helper harness against web/script.js.

The helpers (escapeHtml/escJs/cleanTagDisplay) are the XSS barrier for
remote-site tag text rendered into inline handlers; pin them in CI by
running the .cjs harness whenever node is available (GH runners have it).
"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_js_escape_helpers():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    r = subprocess.run(
        [node, str(ROOT / "test" / "js_escape_helpers.cjs")],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert r.returncode == 0, f"node harness failed:\n{r.stdout}\n{r.stderr}"
    assert "passed" in r.stdout
