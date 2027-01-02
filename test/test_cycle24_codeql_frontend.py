from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def test_bare_startswith_barriers_at_old_alert_sinks():
    s=(ROOT/"core/display_thumb.py").read_text(encoding="utf-8")
    assert s.count("not full.startswith(root + os.sep)")>=1
    assert "not real.startswith(root + os.sep)" in s
    assert "_contained_path" in s and "safe_join" in s
def test_focus_visible_polish():
    assert "button:focus-visible" in (ROOT/"web/css/style.css").read_text(encoding="utf-8")
