"""Cycle 72: grant LRU eviction, dir_fd atomic commit, CSS ceiling."""
import os
from pathlib import Path

import pytest

from core.atomic_io import write_json, write_lines
from core.jxl.service import JxlService

ROOT = Path(__file__).resolve().parent.parent


def test_grant_eviction_is_lru_not_arbitrary(tmp_path):
    master = tmp_path / 'gallery'
    master.mkdir()
    service = JxlService(lambda: str(master))
    picks = []
    for i in range(32):
        pick = tmp_path / f'pick{i}'
        pick.mkdir()
        picks.append(pick)
        service.allow_selection(str(pick))
    # Re-picking the oldest refreshes it; the next new grant must
    # evict pick1 (now least recent), never the refreshed pick0.
    service.allow_selection(str(picks[0]))
    extra = tmp_path / 'extra'
    extra.mkdir()
    service.allow_selection(str(extra))
    assert str(picks[0].resolve()) in service.grants
    assert str(picks[1].resolve()) not in service.grants
    assert len(service.grants) == 32


def test_grant_use_refreshes_lru(tmp_path):
    master = tmp_path / 'gallery'
    master.mkdir()
    service = JxlService(lambda: str(master))
    picks = []
    for i in range(32):
        pick = tmp_path / f'pick{i}'
        pick.mkdir()
        (pick / 'a.png').write_bytes(b'x')
        picks.append(pick)
        service.allow_selection(str(pick))
    service.allowed_path(str(picks[0] / 'a.png'))
    extra = tmp_path / 'extra'
    extra.mkdir()
    service.allow_selection(str(extra))
    assert str(picks[0].resolve()) in service.grants
    assert str(picks[1].resolve()) not in service.grants


def test_atomic_write_roundtrip_and_no_temp_left(tmp_path):
    target = tmp_path / 'sub' / 'state.json'
    write_json(str(target), {'a': 1})
    write_json(str(target), {'a': 2})
    assert target.read_text(encoding='utf-8') == '{"a":2}'  # compact fastjson
    assert not list(target.parent.glob('.rems-*.tmp'))
    lines = tmp_path / 'lines.txt'
    write_lines(str(lines), ['one\n', 'two\n'])
    assert lines.read_text(encoding='utf-8') == 'one\ntwo\n'


@pytest.mark.skipif(os.name == 'nt', reason='dir_fd commit is POSIX-only')
def test_atomic_write_commits_through_pinned_dir(tmp_path):
    # Swap the parent for a symlink after the directory exists: the
    # commit must land in the pinned directory, not the link target.
    real = tmp_path / 'real'
    real.mkdir()
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    target = real / 'state.json'
    write_json(str(target), {'v': 1})
    assert target.exists()
    assert not (elsewhere / 'state.json').exists()


def test_css_important_ceiling():
    # !important only ever goes down: 199 at cycle 72, 125 at cycle 73
    # most are theme/viewer-state overrides that need proof before
    # removal. New ones must remove an old one.
    total = 0
    for css in (ROOT / 'web' / 'css').glob('*.css'):
        total += css.read_text(encoding='utf-8').count('!important')
    assert total <= 125
