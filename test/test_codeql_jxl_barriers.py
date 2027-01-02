"""CodeQL barrier pins: jxl command-line and path injection (#17872/#17871)."""
import os

import pytest

from core.jxl import highbit
from core.jxl.service import JxlService


def test_validated_options_allowlist():
    assert highbit._validated_options(
        ['-c:v', 'libjxl', '-pix_fmt', 'rgba64le', '-distance', '0.1', '-effort', '5']
    ) == ['-c:v', 'libjxl', '-pix_fmt', 'rgba64le', '-distance', '0.1', '-effort', '5']
    assert highbit._validated_options(['-f', 'rawvideo', '-pix_fmt', 'rgba64be'])


@pytest.mark.parametrize('options', [
    ['-i', '/etc/passwd'],
    ['-c:v', 'libjxl; rm -rf /'],
    ['-pix_fmt', '-y'],
    ['-distance', '99'],
    ['-effort', '0'],
    ['-effort'],
])
def test_validated_options_reject_injection(options):
    with pytest.raises(ValueError):
        highbit._validated_options(options)


def test_validated_target_fixed_names_only(tmp_path):
    assert highbit._validated_target('pipe:1') == 'pipe:1'
    target = tmp_path / 'encoded16.jxl'
    assert highbit._validated_target(target) == str(target)
    with pytest.raises(ValueError):
        highbit._validated_target(tmp_path / '-y')
    with pytest.raises(ValueError):
        highbit._validated_target('relative/encoded16.jxl')


def test_command_rejects_bad_threads(tmp_path, monkeypatch):
    monkeypatch.setattr(highbit.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    with pytest.raises(ValueError):
        highbit._command('src', tmp_path / 'encoded16.jxl', '1;evil', ['-c:v', 'png'])
    cmd = highbit._command('src', tmp_path / 'encoded16.jxl', 4, ['-c:v', 'png'])
    assert cmd[0] == '/usr/bin/ffmpeg' and cmd[-1].endswith('encoded16.jxl')


def test_allowed_path_lexical_containment(tmp_path):
    master = tmp_path / 'gallery'
    master.mkdir()
    inside = master / 'a.png'
    inside.write_bytes(b'x')
    service = JxlService(lambda: str(master))
    assert service.allowed_path(str(inside)) == inside.resolve()
    with pytest.raises(ValueError):
        service.allowed_path(str(tmp_path / 'outside.png'))
    with pytest.raises(ValueError):
        service.allowed_path(str(master / '..' / 'outside.png'))
    # Prefix-sibling must not pass the segment check.
    sibling = tmp_path / 'gallery-evil'
    sibling.mkdir()
    (sibling / 'b.png').write_bytes(b'x')
    with pytest.raises(ValueError):
        service.allowed_path(str(sibling / 'b.png'))


def test_allowed_path_grant_and_symlink_escape(tmp_path):
    master = tmp_path / 'gallery'
    master.mkdir()
    outside = tmp_path / 'picked'
    outside.mkdir()
    picked = outside / 'a.png'
    picked.write_bytes(b'x')
    service = JxlService(lambda: str(master))
    service.allow_selection(str(outside))
    assert service.allowed_path(str(picked)) == picked.resolve()
    link = master / 'link.png'
    try:
        os.symlink(picked, link)
    except (OSError, NotImplementedError):
        pytest.skip('symlinks unavailable')
    # Lexically inside, resolves outside both roots: recheck must refuse
    # unless the target itself was granted.
    service.grants.clear()
    with pytest.raises(ValueError):
        service.allowed_path(str(link))
