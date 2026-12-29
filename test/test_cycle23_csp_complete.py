"""Cycle 23: CSP tranches 3+4 done — zero inline handlers, no unsafe-inline."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HANDLER = re.compile(r'\b(onclick|onchange|oninput|onkeydown|onkeyup|onblur|onfocus|'
                     r'oncontextmenu|onerror|onload|onmouseenter|onmouseleave|'
                     r'ondblclick|onsubmit)\s*=')


def test_zero_inline_handlers_in_web():
    offenders = []
    for path in [ROOT / "web/index.html", *sorted((ROOT / "web/js").glob("*.js"))]:
        text = path.read_text(encoding="utf-8")
        for m in HANDLER.finditer(text):
            # property assignments (el.onclick = ...) are not attributes
            if text[max(0, m.start() - 1):m.start()] == ".":
                continue
            offenders.append(f"{path.name}:{m.group(1)}")
    assert offenders == []


def test_no_inline_script_blocks():
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    for tag in re.findall(r"<script[^>]*>", html, re.IGNORECASE):
        assert re.search(r"\bsrc\s*=", tag, re.IGNORECASE), tag


def test_script_src_has_no_unsafe_inline():
    src = (ROOT / "core/web_security.py").read_text(encoding="utf-8")
    assert "_script_src = \"'self' \" + self._login_script_hash" in src
    assert "'unsafe-inline'\"" not in src.split("style-src")[0]


def test_dispatcher_allowlist_no_eval():
    ux = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")
    assert "eval(" not in ux
    assert "CALL_ACTIONS" in ux and "CTX_ACTIONS" in ux
    # every data-action used in index/templates has a dispatcher entry
    used = set()
    for path in [ROOT / "web/index.html", *sorted((ROOT / "web/js").glob("*.js"))]:
        used |= set(re.findall(r'data-action="([a-z-]+)"', path.read_text(encoding="utf-8")))
    used |= set(re.findall(r"data-action=\\?\"([a-z-]+)", (ROOT / "web/js/script.js").read_text(encoding="utf-8")))
    for action in used:
        assert f"'{action}':" in ux, action
