import os
from unittest.mock import Mock

import pytest

from scripts import local_control, run_local

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Shell 进程管理仅限 POSIX")


def test_stop_is_private_to_this_checkout_without_signalling_pids(monkeypatch, tmp_path):
    monkeypatch.setattr(local_control, "RUN", tmp_path)
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("signal sent"))
    (tmp_path / "supervisor.lock").write_text("1")
    assert local_control.request_stop() == 0
    with local_control.supervisor() as stopping:
        assert not stopping()
        with pytest.raises(RuntimeError, match="已有"):
            with local_control.supervisor():
                pytest.fail("duplicate supervisor")
        with pytest.raises(RuntimeError, match="超时"):
            local_control.request_stop(timeout=0)
        assert stopping()
    with local_control.supervisor() as stopping:
        assert not stopping()
    assert local_control.request_stop() == 0


def test_monitor_stops_when_requested_without_killing_other_services():
    common = Mock()
    common.poll.return_value = None
    run_local.monitor({"common": common}, lambda: True)
    common.terminate.assert_not_called()


def test_control_does_not_follow_symlinks(monkeypatch, tmp_path):
    monkeypatch.setattr(local_control, "RUN", tmp_path)
    target = tmp_path / "untouched"
    target.write_text("keep")
    (tmp_path / "supervisor.lock").symlink_to(target)
    with pytest.raises(OSError):
        local_control.request_stop()
    assert target.read_text() == "keep"
