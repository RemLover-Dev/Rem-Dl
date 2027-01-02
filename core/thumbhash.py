"""Compact placeholder hashes (~28 bytes, ThumbHash-style).

A 4x3 grid of average colors, each channel quantized to 4 bits,
packed into 18 bytes + aspect byte, base64url-encoded (~26 chars).
Decoded client-side (web/js/thumbhash.js) into a blurred placeholder
background so cards never flash empty or shift layout. Computed from
the already-cached thumbnail; missing hashes never block the gallery.
"""
import base64

COLS, ROWS = 4, 3


def encode(image):
    """PIL image -> placeholder string, or None."""
    try:
        small = image.convert("RGB").resize((COLS, ROWS))
        px = list(small.getdata())
    except Exception:
        return None
    nibbles = []
    for r, g, b in px:
        nibbles += [r >> 4, g >> 4, b >> 4]
    packed = bytearray()
    for i in range(0, len(nibbles), 2):
        packed.append((nibbles[i] << 4) | nibbles[i + 1])
    w, h = image.size
    if w <= 0 or h <= 0:
        return None
    aspect = max(1, min(254, round(127 * w / max(1, h))))
    packed.append(aspect)
    return base64.urlsafe_b64encode(bytes(packed)).decode().rstrip("=")


def encode_file(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            if im.width * im.height > 160_000_000:
                return None  # placeholder never justifies a bomb decode
            im.draft("RGB", (64, 64))  # JPEG shrink-on-load; no-op else
            im.load()
            return encode(im)
    except Exception:
        return None
