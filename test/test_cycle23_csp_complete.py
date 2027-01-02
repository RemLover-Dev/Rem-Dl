"""Cycle 23: CSP tranches 3+4 done — zero inline handlers, no unsafe-inline.

Cycle 47 (queue #4): the handler list below is the full HTML event-handler
content-attribute set (the old 14-name list missed onpointerdown,
ontouchstart, onwheel, ...), javascript: URLs are scanned too, and the
generated login page in core/web_security.py is in scope. The superseded
cycle-20 (<=126) and tranche-1+2 (<=53) ceilings were retired in favour of
this zero test.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Every on* content attribute in the HTML spec (global, media, pointer,
# touch, animation/transition, window), not just the common dozen.
HANDLER = re.compile(
    r"\b(onabort|onauxclick|onbeforeinput|onbeforematch|onbeforetoggle|"
    r"onblur|oncancel|oncanplay|oncanplaythrough|onchange|onclick|onclose|"
    r"oncontextmenu|oncopy|oncuechange|oncut|ondblclick|ondrag|ondragend|"
    r"ondragenter|ondragleave|ondragover|ondragstart|ondrop|"
    r"ondurationchange|onemptied|onended|onerror|onfocus|onfocusin|"
    r"onfocusout|onformdata|oninput|oninvalid|onkeydown|onkeypress|"
    r"onkeyup|onload|onloadeddata|onloadedmetadata|onloadstart|"
    r"onmousedown|onmouseenter|onmouseleave|onmousemove|onmouseout|"
    r"onmouseover|onmouseup|onpaste|onpause|onplay|onplaying|"
    r"onpointercancel|onpointerdown|onpointerenter|onpointerleave|"
    r"onpointermove|onpointerout|onpointerover|onpointerup|onprogress|"
    r"onratechange|onreset|onresize|onscroll|onscrollend|"
    r"onsecuritypolicyviolation|onseeked|onseeking|onselect|onslotchange|"
    r"onstalled|onsubmit|onsuspend|ontimeupdate|ontoggle|ontouchcancel|"
    r"ontouchend|ontouchmove|ontouchstart|onvolumechange|onwaiting|"
    r"onwheel|onanimationcancel|onanimationend|onanimationiteration|"
    r"onanimationstart|ontransitioncancel|ontransitionend|"
    r"ontransitionrun|ontransitionstart|ongotpointercapture|"
    r"onlostpointercapture|onbeforeunload|onhashchange|onlanguagechange|"
    r"onmessage|onmessageerror|onoffline|ononline|onpagehide|onpageshow|"
    r"onpopstate|onrejectionhandled|onunhandledrejection|onunload|"
    r"onstorage)\s*=",
    re.IGNORECASE,
)
JS_URL = re.compile(
    r"(?:href|src|action|formaction|xlink:href)\s*=\s*[\"']?\s*javascript\s*:",
    re.IGNORECASE,
)
# web/index.html + first-party JS templates + every Python page generator
# (login page in core/web_security.py, SPA shell injection in Rems_Dl.py).
# Only web/vendor/** (third-party) is out of scope.
SCANNED = [ROOT / "web/index.html", *sorted((ROOT / "web/js").glob("*.js")),
           ROOT / "core/web_security.py", ROOT / "Rems_Dl.py"]


def _handler_offenders(path):
    text = path.read_text(encoding="utf-8")
    offenders = []
    for m in HANDLER.finditer(text):
        before = text[max(0, m.start() - 12):m.start()]
        # property assignments (el.onclick = ...) are not attributes
        if before.endswith("."):
            continue
        # JS declarations (const onSeeked = ...) are not attributes either
        if re.search(r"\b(?:const|let|var|function)\s+$", before):
            continue
        offenders.append(f"{path.name}:{m.group(1)}")
    return offenders


def test_zero_inline_handlers_in_web():
    offenders = []
    for path in SCANNED:
        offenders += _handler_offenders(path)
    assert offenders == []


def test_no_javascript_urls():
    offenders = []
    for path in SCANNED:
        text = path.read_text(encoding="utf-8")
        offenders += [f"{path.name}:{m.group(0)}" for m in JS_URL.finditer(text)]
    assert offenders == []


def test_no_inline_script_blocks():
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    for tag in re.findall(r"<script[^>]*>", html, re.IGNORECASE):
        assert re.search(r"\bsrc\s*=", tag, re.IGNORECASE), tag


def test_script_src_has_no_unsafe_inline():
    src = (ROOT / "core/web_security.py").read_text(encoding="utf-8")
    assert "_script_src = \"'self' 'wasm-unsafe-eval' \" + self._login_script_hash" in src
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
