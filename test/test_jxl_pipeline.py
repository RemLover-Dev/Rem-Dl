"""Safety paths of the JXL conversion pipeline: metadata round-trip, a failed
replacement keeping the original, cancellation, and no-clobber publishing."""
import hashlib

import pytest

from core.jxl_metadata import BOX, SIGNATURE, read_record, write_record


def _container(tmp_path, name='image.jxl', payload=b'codestream'):
    path = tmp_path / name
    jxl_box = (8 + len(payload)).to_bytes(4, 'big') + b'jxlc' + payload
    path.write_bytes(SIGNATURE + jxl_box)
    return path


def test_write_record_round_trip_and_replaces_stale(tmp_path):
    path = _container(tmp_path)
    write_record(path, {'text': 'site:danbooru\ntag:1girl'})
    record = read_record(path)
    assert record is not None and record['text'] == 'site:danbooru\ntag:1girl'
    write_record(path, {'text': 'tag:solo'})
    data = path.read_bytes()
    assert data.count(BOX) == 1
    record = read_record(path)
    assert record is not None and record['text'] == 'tag:solo'
    assert b'codestream' in data


def test_write_record_rejects_non_container_and_keeps_file(tmp_path):
    path = tmp_path / 'plain.jxl'
    path.write_bytes(b'not a container')
    with pytest.raises(ValueError):
        write_record(path, {'text': 'x'})
    assert path.read_bytes() == b'not a container'


def test_commit_replacement_failure_keeps_original(tmp_path):
    from core.jxl_service import commit_replacement
    source = tmp_path / 'a.jpg'
    original = b'\xff\xd8\xff\xd9'
    source.write_bytes(original)
    staged = tmp_path / 'staged.jxl'
    staged.write_bytes(b'staged-jxl-bytes')
    digest = hashlib.sha256(original).hexdigest()

    def boom(_source, _target):
        raise RuntimeError('index failed')

    with pytest.raises(RuntimeError):
        commit_replacement(source, staged, 'a.jxl', digest, str(tmp_path), relocate=boom)
    assert source.read_bytes() == original
    assert not (tmp_path / 'a.jxl').exists()
    assert not (tmp_path / 'original.jpg').exists()


def test_run_cancelled_before_start_converts_nothing(tmp_path):
    from PIL import Image
    from core.jxl_service import JxlService
    image = tmp_path / 'a.png'
    Image.new('RGB', (8, 8)).save(image, format='PNG')
    service = JxlService(lambda: str(tmp_path))
    service.cancel_event.set()
    service.run(tmp_path, 'auto', 90, 5, False)
    assert service.job['state'] == 'cancelled'
    assert image.exists()


def test_install_no_clobber_never_overwrites(tmp_path):
    from core.atomic_io import install_no_clobber
    staged = tmp_path / 'staged'
    staged.write_bytes(b'new')
    existing = tmp_path / 'out.jxl'
    existing.write_bytes(b'old')
    target = install_no_clobber(staged, tmp_path, 'out.jxl')
    assert target == tmp_path / 'out (1).jxl'
    assert existing.read_bytes() == b'old'
    assert target.read_bytes() == b'new'
