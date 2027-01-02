# Motion/live photo detection adapted/ported from ImageGlass
# (commit 14efc11), source/ImageGlass.Lib/Common/Photoing/Photos/
# LivePhotoDetector.cs. https://github.com/d2phap/ImageGlass
# Copyright (C) 2010-2027 DUONG DIEU PHAP
# Copyright (C) 2026 Hanekawa and Lord AM (RemLover-Dev) (modifications)
#
# This file is free software under the GNU General Public License
# v3.0 only. See LICENSE / THIRD_PARTY_NOTICES.md.
# SPDX-License-Identifier: GPL-3.0-only
#
# Modifications: ported from C# to Python, 2026-12-31. Extraction
# returns bytes/an offset instead of a temp file (the route streams
# the slice); temp-file registry dropped.
"""Detect and extract the MP4 embedded in Google Pixel / Samsung
Galaxy motion photos. Stateless; bounded reads only (64 KB JPEG head,
2 MB HEIF head, 64 KB tail, backward Samsung marker scan capped at
50 MB files) so a gallery scan never reads whole photos."""
import os
import re

_HEAD_JPEG = 65536
_HEAD_HEIF = 2 * 1024 * 1024
_TAIL = 65536
_SCAN_CHUNK = 256 * 1024
_HEIF_EXTS = (".heic", ".heif", ".hif")
_SAMSUNG_MARKER = b"MotionPhoto_Data"
_MAX_VIDEO_BYTES = 512 * 1024 * 1024  # extract reads into RAM; cap it


def detect(path):
    """(is_motion_photo, embedded_video_offset_from_end)."""
    if not path:
        return False, 0
    try:
        length = os.path.getsize(path)
        if length < 100:
            return False, 0
        found, offset = _from_xmp(path, length)
        if found and _valid_ftyp_at(path, length, offset):
            return True, offset
        # XMP said live but the offset was bad (some Samsung HEIF files
        # report a tiny Container Item:Length pointing at the SEF
        # trailer, not the video) — fall through to the tail scans.
        found, offset = _from_tail(path, length)
        if found:
            return True, offset
        return _from_samsung_scan(path, length)
    except OSError:
        return False, 0


def extract_bytes(path, offset_from_end):
    """Embedded MP4 bytes, or None. Validates the ftyp box first and
    requires the exact declared length, so a truncated/planted offset
    never yields a partial video."""
    if not path or not isinstance(offset_from_end, int) \
            or offset_from_end <= 0 or offset_from_end > _MAX_VIDEO_BYTES:
        return None
    try:
        length = os.path.getsize(path)
        start = length - offset_from_end
        if start < 0 or not _valid_ftyp_at(path, length, offset_from_end):
            return None
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read(offset_from_end)
        return data if len(data) == offset_from_end else None
    except OSError:
        return None


def _valid_ftyp_at(path, length, offset_from_end):
    start = length - offset_from_end
    if start < 0 or start + 8 > length:
        return False
    with open(path, "rb") as fh:
        fh.seek(start)
        header = fh.read(8)
    return len(header) == 8 and header[4:8] == b"ftyp"


def _from_xmp(path, length):
    ext = os.path.splitext(path)[1].lower()
    read_size = min(_HEAD_HEIF if ext in _HEIF_EXTS else _HEAD_JPEG, length)
    with open(path, "rb") as fh:
        head = fh.read(read_size)
    text = head.decode("utf-8", "ignore")
    # Google: GCamera:MotionPhoto="1"; older: GCamera:MicroVideo="1"
    if not re.search(r"(?:MotionPhoto|MicroVideo)=[\"']1[\"']", text):
        return False, 0
    offset = _parse_video_offset(text, length)
    if offset > 0:
        return True, offset
    return _from_tail(path, length)  # marker but no offset: tail scan


def _parse_video_offset(text, length):
    for attr in ("MotionPhotoVideoOffset", "MicroVideoOffset"):
        m = re.search(attr + r"=[\"'](\d{1,12})[\"']", text)
        if m:
            offset = int(m.group(1))
            if 0 < offset < length:
                return offset
    # Container:Directory (Samsung / newer Google): the video item has
    # Item:Semantic="MotionPhoto" and Item:Length="N" on the same
    # <Container:Item .../> element; N is the video byte length.
    idx = text.find('Item:Semantic="MotionPhoto"')
    if idx < 0:
        idx = text.find("Item:Semantic='MotionPhoto'")
    if idx < 0:
        return 0
    start = text.rfind("<", 0, idx)
    if start < 0:
        start = max(0, idx - 500)
    end = text.find("/>", idx)
    if end < 0:
        end = text.find(">", idx)
    element = text[start:end + 2 if end >= 0 else idx + 500]
    m = re.search(r"Item:Length=[\"'](\d{1,12})[\"']", element)
    if m:
        offset = int(m.group(1))
        if 0 < offset < length:
            return offset
    return 0


def _from_tail(path, length):
    read_size = min(_TAIL, length)
    tail_start = length - read_size
    with open(path, "rb") as fh:
        fh.seek(tail_start)
        tail = fh.read(read_size)
    idx = tail.find(_SAMSUNG_MARKER)
    if idx >= 0:
        found, offset = _parse_samsung(tail, idx, tail_start, length)
        if found:
            return True, offset
    idx = _find_ftyp_box(tail)
    if idx >= 4:  # box starts 4 bytes before "ftyp" (size field)
        offset = read_size - (idx - 4)
        if 0 < offset < length:
            return True, offset
    return False, 0


def _find_ftyp_box(buf):
    """Index of the first plausible "ftyp" text, or -1. The 4 bytes
    before it must be a box size in [8, 1024)."""
    pos = 0
    while True:
        idx = buf.find(b"ftyp", pos)
        if idx < 0:
            return -1
        if idx >= 4:
            size = int.from_bytes(buf[idx - 4:idx], "big")
            if 8 <= size < 1024:
                return idx
        pos = idx + 1


def _from_samsung_scan(path, length):
    """Backward chunk scan for MotionPhoto_Data (Samsung HEIF without
    XMP). Files over 50 MB are skipped to bound the I/O."""
    if length > 50 * 1024 * 1024:
        return False, 0
    overlap = 32
    pos = length - _TAIL
    with open(path, "rb") as fh:
        while pos > 0:
            start = max(0, pos - _SCAN_CHUNK)
            fh.seek(start)
            buf = fh.read(min(pos + overlap, length) - start)
            if not buf:
                break
            idx = buf.find(_SAMSUNG_MARKER)
            if idx >= 0:
                found, offset = _parse_samsung(buf, idx, start, length)
                if found:
                    return True, offset
            pos = start
    return False, 0


def _parse_samsung(buf, marker_idx, buf_start, length):
    after = marker_idx + len(_SAMSUNG_MARKER)
    if after >= len(buf):
        return False, 0
    # Versionless: ftyp box directly after the marker (within 32 bytes).
    window = buf[after:after + 32]
    pos = window.find(b"ftyp")
    if pos >= 4:
        offset = length - (buf_start + after + pos - 4)
        if 0 < offset < length:
            return True, offset
    # mpv2: "mpv2" + 4-byte BE video start + 4-byte BE video length.
    if buf[after:after + 4] == b"mpv2" and after + 12 <= len(buf):
        start = int.from_bytes(buf[after + 4:after + 8], "big")
        size = int.from_bytes(buf[after + 8:after + 12], "big")
        if start > 0 and size > 0 and start + size <= length:
            return True, length - start
    return False, 0
