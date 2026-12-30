from pathlib import Path
R=Path(__file__).resolve().parents[1]
css=(R/'web/css/shell.css').read_text(encoding='utf-8'); js=(R/'web/js/script.js').read_text(encoding='utf-8'); app=(R/'web/js/appearance.js').read_text(encoding='utf-8')
def test_all():
 assert '.autosuggest-dropdown{padding:0;' in css  # !important proven redundant cycle73
 assert '.nav-dl-icon{color:#22c55e' in css
 assert '.field-row input[type="checkbox"]' in css and 'flex:none!important' in css
 assert '#ff9ff3' in css
 assert 'blur(18px) brightness(1) saturate(1)!important' in css and 'brightness(.52)' not in css
 assert 'color-wheel-btn' in app and 'Hex color code' in app
 assert "addDanTagName(_typed)" in js
