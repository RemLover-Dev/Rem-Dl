"""Extensions panel: code kept, frontend hidden by default.

Hanekawa (2026-12-30): keep the extension backend, hide the panel in
the frontend. The panel only appears when the server runs with
REMS_ALLOW_LOCAL_EXT=1 — the same opt-in that gates installing one.
"""
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("bypass_access_guard")

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")


def _get_index(monkeypatch, env_value):
    import Rems_Dl

    if env_value is None:
        monkeypatch.delenv("REMS_ALLOW_LOCAL_EXT", raising=False)
    else:
        monkeypatch.setenv("REMS_ALLOW_LOCAL_EXT", env_value)
    Rems_Dl.app.config["TESTING"] = True
    headers = {"User-Agent": "RemsDlDesktopApp/1.0"}
    with Rems_Dl.app.test_client() as client:
        response = client.get("/", headers=headers)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_panel_markup_hidden_by_default():
    # markup and wiring stay (backend untouched), panel ships hidden
    assert 'id="extensionsPanel"' in INDEX
    assert 'id="extensionsTitle"' in INDEX
    panel_tag = INDEX.split('id="extensionsPanel"', 1)[1].split(">", 1)[0]
    assert "hidden" in panel_tag
    # a display rule must not resurrect the hidden panel
    assert ".extensions-tools[hidden],#pluginsPanel[hidden]{display:none}" in SHELL


def test_plugins_panel_hidden():
    # Hanekawa 2026-12-31: hide the Plugins box too; code/routes stay
    assert 'id="pluginsPanel"' in INDEX
    assert 'id="pluginsTitle"' in INDEX
    panel_tag = INDEX.split('id="pluginsPanel"', 1)[1].split(">", 1)[0]
    assert "hidden" in panel_tag


def test_frontend_reveals_only_with_server_meta():
    assert "rems-extensions-ui" in SCRIPT
    assert "extensionsUiEnabled" in SCRIPT
    # no catalog request at all while the panel is hidden
    assert "if (!extensionsUiEnabled) return;" in SCRIPT


def test_index_omits_extensions_meta_without_env(monkeypatch):
    html = _get_index(monkeypatch, None)
    assert 'name="rems-extensions-ui"' not in html
    # panel markup is still served, just hidden
    assert 'id="extensionsPanel"' in html


def test_index_omits_extensions_meta_for_other_env_values(monkeypatch):
    for value in ("0", "true", "yes", ""):
        html = _get_index(monkeypatch, value)
        assert 'name="rems-extensions-ui"' not in html, value


def test_index_stamps_extensions_meta_with_env_opt_in(monkeypatch):
    html = _get_index(monkeypatch, "1")
    assert '<meta name="rems-extensions-ui" content="1">' in html
