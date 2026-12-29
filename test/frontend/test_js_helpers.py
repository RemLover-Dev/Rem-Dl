"""Run the Node escape-helper harness against web/script.js.

The helpers (escapeHtml/escJs/cleanTagDisplay) are the XSS barrier for
remote-site tag text rendered into inline handlers; pin them in CI by
running the .cjs harness whenever node is available (GH runners have it).
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_js_escape_helpers():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    r = subprocess.run(
        [node, str(ROOT / "test" / "frontend" / "js_escape_helpers.cjs")],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert r.returncode == 0, f"node harness failed:\n{r.stdout}\n{r.stderr}"
    assert "passed" in r.stdout


def test_web_js_syntax():
    # Glob, not a hand-kept list: appearance/viewer/gpu-lanczos were loaded
    # by index.html but missing from the old list, so a syntax error in them
    # shipped silently. New web/js files are now covered automatically.
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    js_files = sorted((ROOT / "web" / "js").glob("*.js"))
    assert js_files, "no web/js files found"
    for path in js_files:
        r = subprocess.run(
            [node, "--check", str(path)],
            capture_output=True, text=True, timeout=60, cwd=str(ROOT))
        assert r.returncode == 0, f"JS syntax check failed for {path.name}:\n{r.stderr}"


def test_index_html_local_assets_exist():
    # A renamed/moved asset breaks the UI at runtime only; fail in CI instead.
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="([^"#]+)"', html)
    missing = [
        ref for ref in refs
        if not ref.startswith(("http://", "https://", "//", "data:"))
        and not (ROOT / "web" / ref.split("?")[0]).exists()
    ]
    assert not missing, f"index.html references missing assets: {missing}"


def test_index_html_no_duplicate_ids_and_balanced_tags():
    # Cycle-3 audit: the X tab reused id="dlText_sankaku" (its progress
    # text never updated; Sankaku's got both) and a stray </div> after the
    # Sankaku tab pushed every later tab outside the layout container.
    from collections import Counter
    from html.parser import HTMLParser

    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    dupes = [i for i, n in Counter(re.findall(r'\bid="([^"]+)"', html)).items() if n > 1]
    assert not dupes, f"duplicate id attributes: {dupes}"
    assert 'id="dlText_x"' in html

    void = {"meta", "link", "img", "br", "hr", "input", "source", "col",
            "area", "base", "wbr", "track", "embed"}

    class Checker(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack, self.errors = [], []

        def handle_starttag(self, tag, attrs):
            if tag not in void:
                self.stack.append((tag, self.getpos()))

        def handle_endtag(self, tag):
            if tag in void:
                return
            if self.stack and self.stack[-1][0] == tag:
                self.stack.pop()
            elif any(t == tag for t, _ in self.stack):
                while self.stack[-1][0] != tag:
                    self.errors.append(f"unclosed {self.stack.pop()}")
                self.stack.pop()
            else:
                self.errors.append(f"extra </{tag}> at {self.getpos()}")

    checker = Checker()
    checker.feed(html)
    assert not checker.errors, checker.errors
    assert not checker.stack, f"unclosed at EOF: {checker.stack}"


def test_plan_confirm_settles_on_cancel():
    # planConfirm's promise only resolved on OK/Escape; Cancel and
    # overlay clicks closed the modal but left awaited callers hanging.
    src = (ROOT / "web" / "js" / "planning.js").read_text(encoding="utf-8")
    body = src.split("function planConfirm", 1)[1].split("\nfunction ", 1)[0]
    assert body.count("resolve(false)") >= 3  # Escape, Cancel, overlay
    assert "resolve(true)" in body


def test_appearance_and_ux_hardening():
    # Cycle 4: theme/surface saves failed silently (unhandled fetch
    # rejection), an unknown theme mode was persisted verbatim, the nav
    # filter destroyed the user's collapsed groups on clear, and ux.js
    # crashed if optional elements were absent.
    app = (ROOT / "web" / "js" / "appearance.js").read_text(encoding="utf-8")
    assert '["dark", "light", "system"].includes(mode)' in app
    assert app.count(".catch(") >= 2
    ux = (ROOT / "web" / "js" / "ux.js").read_text(encoding="utf-8")
    assert "preFilterCollapsed" in ux
    assert "const optionsEl" in ux
    assert "if (!banner) return;" in ux


def test_ci_matrix_covers_supported_pythons():
    yml = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "matrix:" in yml and "'3.10'" in yml and "'3.12'" in yml
    assert "fail-fast: false" in yml
