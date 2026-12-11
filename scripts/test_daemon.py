"""daemon 复用优先（ensure-daemon）的纯逻辑测试，不真正启动常驻进程。"""
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from daemon import is_running, wait_ready  # noqa: E402


def test_is_running_detects_listener():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen(1)
    try:
        assert is_running(port) is True
    finally:
        srv.close()
    assert is_running(port) is False


def test_wait_ready_existing_file(tmp_path):
    (tmp_path / "daemon.ready").write_text("1", encoding="utf-8")
    assert wait_ready(str(tmp_path), timeout=1.0) is True


def test_wait_ready_timeout(tmp_path):
    assert wait_ready(str(tmp_path), timeout=0.3) is False
