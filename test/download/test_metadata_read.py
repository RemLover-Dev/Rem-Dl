from core.shared import read_image_metadata, write_image_metadata


def test_jpeg_roundtrip(tmp_path):
    p = tmp_path / "a.jpg"
    p.write_bytes(b"\xff\xd8\xff\xd9")
    write_image_metadata(str(p), ["solo", "smile"], ["artist_x"], "gelbooru",
                         characters=["rem"], metadata_tags=["highres"])
    meta = read_image_metadata(str(p))
    assert meta is not None
    assert "site:gelbooru" in meta
    assert "artist:artist_x" in meta
    assert "character:rem" in meta
    assert "tag:solo" in meta
    # file still starts with SOI — no recompression, byte-inject only
    assert p.read_bytes()[:2] == b"\xff\xd8"


def test_png_roundtrip(tmp_path):
    from PIL import Image
    p = tmp_path / "b.png"
    Image.new("RGB", (1, 1)).save(p)
    write_image_metadata(str(p), ["duo"], ["artist_y"], "zerochan", copyrights=["franxx"])
    meta = read_image_metadata(str(p))
    assert meta is not None
    assert "site:zerochan" in meta
    assert "copyright:franxx" in meta
    assert "tag:duo" in meta
    # rewrite replaces the stale block instead of stacking a second one
    write_image_metadata(str(p), ["solo"], ["artist_z"], "zerochan")
    meta2 = read_image_metadata(str(p))
    assert meta2 is not None and "tag:solo" in meta2 and "tag:duo" not in meta2


def test_read_missing_and_unsupported(tmp_path):
    assert read_image_metadata(str(tmp_path / "nope.jpg")) is None
    p = tmp_path / "c.webp"
    p.write_bytes(b"RIFFxxxxWEBP")
    assert read_image_metadata(str(p)) is None


def test_webp_roundtrip(tmp_path):
    from PIL import Image
    p = tmp_path / "d.webp"
    Image.new("RGB", (2, 2), (255, 0, 0)).save(p)
    original = p.read_bytes()
    write_image_metadata(str(p), ["solo"], ["artist_x"], "rule34")
    meta = read_image_metadata(str(p))
    assert meta is not None
    assert "site:rule34" in meta and "tag:solo" in meta and "artist:artist_x" in meta
    after = p.read_bytes()
    # image chunks before our append are byte-identical — no re-encode
    assert original[12:] in after
    Image.open(p).load()  # still a valid WebP
    # rewrite replaces instead of stacking
    write_image_metadata(str(p), ["duo"], ["artist_y"], "rule34")
    meta2 = read_image_metadata(str(p))
    assert meta2 is not None and "tag:duo" in meta2 and "tag:solo" not in meta2
    Image.open(p).load()


def test_gif_roundtrip(tmp_path):
    from PIL import Image
    p = tmp_path / "e.gif"
    Image.new("P", (2, 2)).save(p)
    write_image_metadata(str(p), ["smile"], ["artist_g"], "nekos_best")
    meta = read_image_metadata(str(p))
    assert meta is not None
    assert "site:nekos_best" in meta and "tag:smile" in meta
    Image.open(p).load()
    write_image_metadata(str(p), ["wave"], ["artist_g"], "nekos_best")
    meta2 = read_image_metadata(str(p))
    assert meta2 is not None and "tag:wave" in meta2 and "tag:smile" not in meta2
    Image.open(p).load()


def test_mp4_and_avi_roundtrip(tmp_path):
    ftyp = (24).to_bytes(4, "big") + b"ftypisom" + (512).to_bytes(4, "big") + b"isomiso2"
    mdat = (16).to_bytes(4, "big") + b"mdat" + b"\x00" * 8
    mp4 = tmp_path / "f.mp4"
    mp4.write_bytes(ftyp + mdat)
    write_image_metadata(str(mp4), ["clip"], ["artist_v"], "sankaku")
    meta = read_image_metadata(str(mp4))
    assert meta is not None and "site:sankaku" in meta and "tag:clip" in meta
    data = mp4.read_bytes()
    assert data[4:8] == b"ftyp" and data[8:24] == ftyp[8:]  # ftyp untouched, still first
    assert b"mdat" in data

    avi_body = b"AVI " + b"LIST" + (4).to_bytes(4, "little") + b"hdrl"
    avi = tmp_path / "g.avi"
    avi.write_bytes(b"RIFF" + len(avi_body).to_bytes(4, "little") + avi_body)
    write_image_metadata(str(avi), ["clip"], ["artist_v"], "rule34")
    meta = read_image_metadata(str(avi))
    assert meta is not None and "site:rule34" in meta and "tag:clip" in meta
    assert avi.read_bytes()[8:12] == b"AVI "


def _synthetic_mp4(marker=b"SAMPLEDATA"):
    # ftyp(24) + moov(28, holds stco with one entry) + mdat header(8) = 60
    ftyp = (24).to_bytes(4, "big") + b"ftypisom" + (0).to_bytes(4, "big") + b"isomiso2"
    stco = (20).to_bytes(4, "big") + b"stco" + b"\x00" * 4 + \
        (1).to_bytes(4, "big") + (60).to_bytes(4, "big")
    moov = (len(stco) + 8).to_bytes(4, "big") + b"moov" + stco
    mdat = (8 + len(marker)).to_bytes(4, "big") + b"mdat" + marker
    return ftyp + moov + mdat


def test_mp4_metadata_keeps_chunk_offsets_valid(tmp_path):
    # stco holds absolute file offsets: any box inserted before mdat shifts
    # them and the video stops decoding (this exact bug shipped once)
    p = tmp_path / "c.mp4"
    p.write_bytes(_synthetic_mp4())
    write_image_metadata(str(p), ["clip"], ["artist_v"], "dan")
    data = p.read_bytes()
    assert data[60:70] == b"SAMPLEDATA"  # chunk offset still lands on payload
    assert data.rfind(b"rems") > data.find(b"mdat")  # rems box is trailing
    meta = read_image_metadata(str(p))
    assert meta is not None and "site:dan" in meta and "tag:clip" in meta
    # rewrite on a file already carrying metadata must stay stable
    write_image_metadata(str(p), ["wave"], ["artist_v"], "dan")
    data = p.read_bytes()
    assert data[60:70] == b"SAMPLEDATA"
    meta = read_image_metadata(str(p))
    assert meta is not None and "tag:wave" in meta and "tag:clip" not in meta


def test_mp4_metadata_repairs_front_inserted_box(tmp_path):
    # files written by the old buggy writer (rems between ftyp and moov)
    # are undecodable; a metadata rewrite moves rems to the end and the
    # original chunk offsets become valid again
    ftyp = (24).to_bytes(4, "big") + b"ftypisom" + (0).to_bytes(4, "big") + b"isomiso2"
    payload = b"Rems_Dl\nsite:dan\ntag:old"
    rems = (len(payload) + 8).to_bytes(4, "big") + b"rems" + payload
    rest = _synthetic_mp4()[len(ftyp):]  # moov + mdat, offsets valid for this layout
    p = tmp_path / "d.mp4"
    p.write_bytes(ftyp + rems + rest)
    assert p.read_bytes()[60:70] != b"SAMPLEDATA"  # broken: offset shifted
    write_image_metadata(str(p), ["clip"], ["artist_v"], "dan")
    data = p.read_bytes()
    assert data[60:70] == b"SAMPLEDATA"  # front box moved to end, offsets valid
    meta = read_image_metadata(str(p))
    assert meta is not None and "tag:old" not in meta and "tag:clip" in meta


def test_webm_roundtrip(tmp_path):
    ebml = b"\x1a\x45\xdf\xa3" + b"\x84" + b"\x00\x00\x00\x00"
    info = b"\x15\x49\xa9\x66" + b"\x83" + b"\x00\x00\x00"
    segment = b"\x18\x53\x80\x67" + bytes([0x80 | len(info)]) + info
    p = tmp_path / "h.webm"
    p.write_bytes(ebml + segment)
    write_image_metadata(str(p), ["loop"], ["artist_w"], "rule34")
    meta = read_image_metadata(str(p))
    assert meta is not None
    assert "site:rule34" in meta and "tag:loop" in meta
    # Segment header/size field position untouched (value grows in place)
    data = p.read_bytes()
    assert data[:13] == (ebml + segment)[:13]
    write_image_metadata(str(p), ["loop2"], ["artist_w"], "rule34")
    meta2 = read_image_metadata(str(p))
    # read returns only the newest Tags (searched from EOF)
    assert meta2 is not None and "tag:loop2" in meta2


def test_mp4_largesize_mdat_survives_streaming_rewrite(tmp_path):
    # mdat with a 64-bit largesize header (sz==1) must stream through intact
    ftyp = (24).to_bytes(4, "big") + b"ftypisom" + (512).to_bytes(4, "big") + b"isomiso2"
    largesize = (1).to_bytes(4, "big") + b"mdat" + (24).to_bytes(8, "big") + b"DATA" * 2
    p = tmp_path / "big.mp4"
    p.write_bytes(ftyp + largesize)
    write_image_metadata(str(p), ["clip"], ["artist_v"], "dan")
    data = p.read_bytes()
    assert data[:24] == ftyp
    assert data[24:48] == largesize
    assert data.rfind(b"rems") > data.find(b"mdat")
    meta = read_image_metadata(str(p))
    assert meta is not None and "tag:clip" in meta


def test_mp4_non_ftyp_is_left_unchanged(tmp_path):
    p = tmp_path / "x.mp4"
    p.write_bytes(b"not a video at all")
    write_image_metadata(str(p), ["clip"], ["artist_v"], "dan")
    assert p.read_bytes() == b"not a video at all"
    assert not (tmp_path / "x.mp4.meta").exists()


def test_embed_preserves_mode_and_bytes_outside_segment(tmp_path):
    import os
    import stat

    from PIL import Image
    cases = {}
    jpg = tmp_path / "m.jpg"
    Image.new("RGB", (64, 48), (10, 20, 30)).save(jpg, format="JPEG")
    cases["jpg"] = jpg
    png = tmp_path / "m.png"
    Image.new("RGB", (64, 48), (10, 20, 30)).save(png)
    cases["png"] = png
    webp = tmp_path / "m.webp"
    Image.new("RGB", (64, 48), (10, 20, 30)).save(webp)
    cases["webp"] = webp
    gif = tmp_path / "m.gif"
    Image.new("P", (64, 48)).save(gif)
    cases["gif"] = gif
    for ext, p in cases.items():
        original = p.read_bytes()
        os.chmod(p, 0o640)
        write_image_metadata(str(p), ["solo"], ["artist_x"], "gelbooru")
        assert stat.S_IMODE(os.stat(p).st_mode) == 0o640, ext
        assert "tag:solo" in (read_image_metadata(str(p)) or ""), ext
        after = p.read_bytes()
        if ext == "jpg":
            # removing our COM segment restores the original exactly
            assert after[2:4] == b"\xff\xfe"
            seglen = int.from_bytes(after[4:6], "big")
            assert after[:2] + after[2 + 2 + seglen:] == original
        elif ext == "png":
            assert after[:8] == original[:8]
            assert original[8:8 + 25] in after  # IHDR chunk untouched
        Image.open(p).load()


def test_embed_mkv_mp4_preserve_mode(tmp_path):
    import os
    import stat
    ebml = b"\x1a\x45\xdf\xa3" + b"\x84" + b"\x00\x00\x00\x00"
    info = b"\x15\x49\xa9\x66" + b"\x83" + b"\x00\x00\x00"
    segment = b"\x18\x53\x80\x67" + bytes([0x80 | len(info)]) + info
    mkv = tmp_path / "m.mkv"
    mkv.write_bytes(ebml + segment + b"\x00" * 100000)
    os.chmod(mkv, 0o604)
    write_image_metadata(str(mkv), ["clip"], [], "dan")
    assert stat.S_IMODE(os.stat(mkv).st_mode) == 0o604
    assert "tag:clip" in (read_image_metadata(str(mkv)) or "")

    mp4 = tmp_path / "m.mp4"
    mp4.write_bytes(_synthetic_mp4())
    os.chmod(mp4, 0o640)
    write_image_metadata(str(mp4), ["clip"], [], "dan")
    assert stat.S_IMODE(os.stat(mp4).st_mode) == 0o640


def test_embed_malformed_png_untouched_and_truncated_tail_kept(tmp_path):
    from PIL import Image
    p = tmp_path / "bad.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x05tEXtHello\x00\x00\x00\x00")
    before = p.read_bytes()
    write_image_metadata(str(p), ["solo"], [], "dan")  # no IHDR: no-op
    assert p.read_bytes() == before

    q = tmp_path / "tail.png"
    Image.new("RGB", (4, 4)).save(q)
    with open(q, "ab") as f:
        f.write(b"TRAILJUNK")
    write_image_metadata(str(q), ["solo"], [], "dan")
    assert q.read_bytes().endswith(b"TRAILJUNK")
    assert "tag:solo" in (read_image_metadata(str(q)) or "")


def test_embed_isolated_skips_spawn_for_non_embeddable(tmp_path, monkeypatch):
    from core import media_sandbox, shared
    p = tmp_path / "x.bmp"
    p.write_bytes(b"BM" + b"\x00" * 100)

    def boom(*a, **k):
        raise AssertionError("sandbox spawned for a non-embeddable ext")

    monkeypatch.setattr(media_sandbox, "run_media_python", boom)
    shared._embed_metadata_isolated(str(p), ["solo"], [], "dan")
    assert p.read_bytes() == b"BM" + b"\x00" * 100
