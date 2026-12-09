import io

from PIL import Image

from workers.x_twitter import stitch_strips


def _jpeg(im):
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _wide():
    im = Image.new("RGB", (300, 120))
    px = im.load()
    for y in range(120):
        for x in range(300):
            px[x, y] = (x * 255 // 300, y * 2, (x + y) % 256)
    return im


def test_strips_of_one_image_are_glued_back_together():
    im = _wide()
    blobs = [_jpeg(im.crop((x0, 0, x1, 120))) for x0, x1 in ((0, 100), (100, 160), (160, 300))]

    out = stitch_strips(blobs)

    assert out is not None and out.startswith(b"\x89PNG")
    glued = Image.open(io.BytesIO(out)).convert("RGB")
    assert glued.size == (300, 120)
    diff = 0
    a, b = im.load(), glued.load()
    for y in range(0, 120, 5):
        for x in range(0, 300, 5):
            diff += sum(abs(a[x, y][i] - b[x, y][i]) for i in range(3))
    assert diff / (24 * 60) < 8


def test_unrelated_images_are_not_stitched():
    noise = Image.effect_noise((300, 120), 80).convert("RGB")
    assert stitch_strips([_jpeg(_wide()), _jpeg(noise)]) is None


def test_mismatched_heights_are_not_stitched():
    assert stitch_strips([_jpeg(_wide()), _jpeg(_wide().resize((100, 60)))]) is None


def test_single_photo_is_not_stitched():
    assert stitch_strips([_jpeg(_wide())]) is None
