"""Lane C T3: crop/annotation vector ops + non-destructive export."""
import os

import pytest
from PIL import Image

from core import edit_ops


def _img(w=100, h=80, color=(10, 20, 30)):
    return Image.new("RGB", (w, h), color)


def test_clamp_crop_pixel_exact_and_aspect():
    assert edit_ops.clamp_crop({"x": 90, "y": 70, "w": 50, "h": 50}, 100, 80) \
        == {"x": 90, "y": 70, "w": 10, "h": 10}
    c = edit_ops.clamp_crop({"x": 0, "y": 0, "w": 100, "h": 80}, 100, 80, "1:1")
    assert c == {"x": 0, "y": 0, "w": 80, "h": 80}
    c = edit_ops.clamp_crop({"x": 0, "y": 0, "w": 100, "h": 80}, 100, 80, "16:9")
    assert c["w"] == 100 and c["h"] == 56  # floor(100*9/16), never grows
    c = edit_ops.clamp_crop({"x": 5, "y": 5, "w": 50, "h": 40}, 100, 80,
                            "original")
    assert (c["w"], c["h"]) == (50, 40)


def test_validate_ops_rejects_garbage():
    with pytest.raises(ValueError):
        edit_ops.validate_ops([{"type": "spray"}], 100, 80)
    with pytest.raises(ValueError):
        edit_ops.validate_ops(
            [{"type": "rect", "x0": 0, "y0": 0, "x1": 1, "y1": 1,
              "color": "red"}], 100, 80)
    with pytest.raises(ValueError):
        edit_ops.validate_ops(
            [{"type": "freehand", "points": [[0, 0]]}], 100, 80)
    ops = edit_ops.validate_ops(
        [{"type": "arrow", "x0": -5, "y0": 0, "x1": 999, "y1": 40}], 100, 80)
    assert ops[0]["x0"] == 0 and ops[0]["x1"] == 99  # clamped, not rejected


def test_render_all_op_types_then_crop():
    ops = [
        {"type": "arrow", "x0": 5, "y0": 5, "x1": 60, "y1": 40,
         "color": "#ff0000", "width": 3},
        {"type": "rect", "x0": 10, "y0": 10, "x1": 50, "y1": 30,
         "color": "#00ff00", "width": 2},
        {"type": "ellipse", "x0": 20, "y0": 20, "x1": 70, "y1": 60,
         "color": "#0000ff", "width": 2},
        {"type": "line", "x0": 0, "y0": 79, "x1": 99, "y1": 79,
         "color": "#ffffff", "width": 1},
        {"type": "freehand", "points": [[1, 1], [30, 30], [60, 10]],
         "color": "#ffff00", "width": 2},
        {"type": "text", "x": 8, "y": 50, "text": "hi",
         "color": "#ffffff", "size": 16},
    ]
    out = edit_ops.render(_img(), crop={"x": 0, "y": 0, "w": 80, "h": 80},
                          ops=ops)
    assert out.size == (80, 80) and out.mode == "RGBA"
    assert out.getpixel((30, 10))[:3] == (0, 255, 0)  # rect corner drawn


def test_export_never_overwrites_without_confirm(tmp_path):
    src = tmp_path / "a.png"
    _img().save(src)
    before = src.read_bytes()
    with pytest.raises(PermissionError):
        edit_ops.export_edit(str(src), str(src),
                             crop={"x": 0, "y": 0, "w": 10, "h": 10})
    assert src.read_bytes() == before
    dst = tmp_path / "a_edited.png"
    edit_ops.export_edit(str(src), str(dst),
                         crop={"x": 0, "y": 0, "w": 10, "h": 10})
    assert Image.open(dst).size == (10, 10)
    with pytest.raises(FileExistsError):
        edit_ops.export_edit(str(src), str(dst))
    edit_ops.export_edit(str(src), str(src), overwrite_original=True,
                         crop={"x": 0, "y": 0, "w": 5, "h": 5})
    assert Image.open(src).size == (5, 5)


def test_unique_path_and_jpeg_flatten(tmp_path):
    src = tmp_path / "b.png"
    Image.new("RGBA", (20, 20), (255, 0, 0, 128)).save(src)
    dst = edit_ops.unique_path(str(tmp_path / "b_edited.jpg"))
    edit_ops.export_edit(str(src), dst)
    assert Image.open(dst).mode == "RGB"
    assert edit_ops.unique_path(dst).endswith("b_edited_1.jpg")
    assert os.path.exists(src)


@pytest.mark.usefixtures("bypass_access_guard")
def test_edit_export_route_save_as_copy(tmp_path, monkeypatch):
    import Rems_Dl
    monkeypatch.setattr(Rems_Dl, "MASTER_FOLDER", str(tmp_path))
    monkeypatch.setattr(Rems_Dl.shared, "MASTER_FOLDER", str(tmp_path))
    _img().save(tmp_path / "pic.png")
    http = Rems_Dl.app.test_client()
    r = http.post("/api/gallery/edit_export", json={
        "filepath": "pic.png", "crop": {"x": 0, "y": 0, "w": 40, "h": 40},
        "aspect": "1:1",
        "ops": [{"type": "arrow", "x0": 1, "y0": 1, "x1": 30, "y1": 30,
                 "color": "#ff0000", "width": 2}]})
    assert r.status_code == 200, r.data
    assert r.get_json()["saved"] == "pic_edited.png"
    assert Image.open(tmp_path / "pic.png").size == (100, 80)  # untouched
    assert Image.open(tmp_path / "pic_edited.png").size == (40, 40)
    r = http.post("/api/gallery/edit_export", json={
        "filepath": "../outside.png", "crop": None, "ops": []})
    assert r.status_code == 403
