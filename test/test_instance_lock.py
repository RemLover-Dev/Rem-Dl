"""One-instance lock: a second holder must be refused, closing frees it."""
import pytest

import Rems_Dl


def test_second_holder_is_refused_until_first_releases(tmp_path):
    lock_path = str(tmp_path / "instance.lock")
    first = Rems_Dl._acquire_instance_lock(lock_path)
    assert first is not None
    try:
        with pytest.raises(BlockingIOError):
            Rems_Dl._acquire_instance_lock(lock_path)
    finally:
        first.close()
    second = Rems_Dl._acquire_instance_lock(lock_path)
    assert second is not None
    second.close()
