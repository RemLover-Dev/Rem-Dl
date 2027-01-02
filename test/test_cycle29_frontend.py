from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "web/index.html").read_text(encoding="utf-8")
SHELL = (ROOT / "web/css/shell.css").read_text(encoding="utf-8")
SCRIPT = (ROOT / "web/js/script.js").read_text(encoding="utf-8")
UX = (ROOT / "web/js/ux.js").read_text(encoding="utf-8")

def test_extensions_panel_present():
    assert 'id="extensionsTitle"' in INDEX
    assert 'id="extensionsList"' in INDEX
    assert 'id="extensionRepo"' in INDEX
    # no inline style added (cycle28 ratchet stays at 141)
    assert INDEX.count('style="') <= 141
    assert ".extensions-tools{grid-column:1/-1}" in SHELL

def test_extensions_actions_registered():
    for action in ("extension-install", "extension-toggle",
                   "extension-uninstall", "extension-check-update"):
        assert f"'{action}':" in UX
    assert "loadExtensions: () => loadExtensions()" in UX
    assert "installExtensionFromForm: () => installExtensionFromForm()" in UX

def test_quarantine_surfacing_defensive():
    # badges only from fields the backend actually sent
    for needle in ("ext.quarantined", "ext.integrity === 'mismatch'",
                   "ext.integrity === 'missing'", "ext.verified === false",
                   "ext.allow_unverified", "Quarantined",
                   "Enabled, not active"):
        assert needle in SCRIPT
    # enable blocked while quarantined without explicit allowance
    assert "enableBlocked" in SCRIPT
    # extension-supplied markup is never rendered
    assert "contributions" not in SCRIPT.split("Extensions panel")[1].split("let historyTags")[0].replace(
        "Contributions/manifest markup is", "")
    # catalog fields escaped, load is seq-guarded and lazy on Options open
    assert "escapeHtml(ext.description)" in SCRIPT
    assert "_extensionsSeq" in SCRIPT
    assert 'if (tabName === "Options") loadExtensions();' in SCRIPT

def test_queue_chip_keyboard():
    assert 'chip.setAttribute("aria-expanded"' in SCRIPT
    assert "chip.tabIndex = 0" in SCRIPT
    assert "e.target !== chip" in SCRIPT

def test_light_islands_and_touch_and_narrow():
    assert '[data-theme="light"] .gallery-toolbar select' in SHELL
    # cycle37: shell light-option rule was dead (style.css !important wins)
    assert '[data-theme="light"] select option' not in SHELL
    assert ".queue-x{min-width:44px;min-height:44px}" in SHELL
    assert ".dl-params-grid{grid-template-columns:repeat(auto-fit" in SHELL
    assert 'class="dl-params-grid"' in INDEX

def test_shadowed_css_removed():
    style = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    assert "linear-gradient(45deg, #2ecc71" not in style
    assert SHELL.count(".progress-bar-bg { height: 8px; }") == 0

def test_history_notif_cards_themed():
    assert "rgba(15, 15, 20, 0.75)" not in SCRIPT
    style = (ROOT / "web/css/style.css").read_text(encoding="utf-8")
    assert ".gallery-card-badge.site" not in style
    assert ".tag-chip" not in SHELL
