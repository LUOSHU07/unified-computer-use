"""CDP 快通道的纯逻辑单测：停用条件、连接错误识别、断连断开。

不依赖浏览器/daemon。覆盖此前隐藏的 bug：一次业务失败（找不到标签页）会
把快通道永久停用；以及断连后不重连、close 不释放快通道资源。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import drivers.fast_shot as fs_mod  # noqa: E402
from drivers.bsk import BskDriver  # noqa: E402
from drivers.fast_shot import FastShot  # noqa: E402


class FakeFastShot:
    """只实现 _try_fast_shot 依赖的接口。"""

    def __init__(self, connected: bool, ever_connected: bool, ok: bool):
        self._browser = object() if connected else None
        self._ever_connected = ever_connected
        self._ok = ok
        self.last_error = "模拟失败"

    @property
    def connected(self) -> bool:
        return self._browser is not None

    @property
    def ever_connected(self) -> bool:
        return self._ever_connected

    def capture(self, target_url, out_path) -> bool:
        return self._ok


def _driver(fake) -> BskDriver:
    d = BskDriver.__new__(BskDriver)
    d._fast_shot = fake
    d._fast_shot_disabled = False
    d._fast_shot_error = None
    d._page_url = "https://example.com/"
    return d


@pytest.mark.parametrize("connected,ever,ok,expect_disable", [
    (False, False, False, True),   # 端点不通，从未连上 → 停用
    (True,  True,  False, False),  # 业务失败，连接在 → 不停用
    (False, True,  False, False),  # 断连，曾连上 → 不停用（下次重连）
    (True,  True,  True,  False),  # 成功 → 不停用
])
def test_try_fast_shot_disable_condition(connected, ever, ok, expect_disable):
    d = _driver(FakeFastShot(connected, ever, ok))
    r = d._try_fast_shot("x.png")
    assert r is ok
    assert d._fast_shot_disabled is expect_disable


@pytest.mark.parametrize("msg,expect", [
    ("Target closed", True),
    ("Browser has been closed", True),
    ("Connection closed", True),
    ("Protocol error (Target closed)", True),
    ("Page.screenshot: Timeout 30000ms exceeded.", False),  # 页面挂死，非连接错误
    ("未找到 URL 匹配的标签页", False),
    ("", False),
])
def test_is_connection_error(msg, expect):
    assert fs_mod._is_connection_error(msg) is expect


class _CaptureFake(FastShot):
    """覆盖 Playwright 依赖，验证截图抛连接错误时会主动断开。"""

    def __init__(self):
        self._cdp_url = "ws://fake"
        self._pw = object()
        self._browser = object()
        self._last_error = None
        self._connect_ms = 0.0
        self._ever_connected = True
        self._pool = None
        self._closed = False

    def _ensure(self):
        return True

    def _pages(self):
        class _Page:
            url = "https://example.com/"

            def screenshot(self, path=None, timeout=None):
                raise RuntimeError("Target closed")

        return [_Page()]

    def _close_partial(self):
        self._closed = True
        self._browser = None
        self._pw = None


def test_capture_in_thread_disconnects_on_connection_error():
    fake = _CaptureFake()
    r = fake._capture_in_thread("https://example.com/", "x.png")
    assert r is False
    assert fake._closed is True
    assert fake._browser is None


def test_close_releases_pool():
    """close() 未连接时不应创建线程池，连接过则 shutdown 后置空。"""
    f = FastShot("ws://fake")
    f.close()  # 从未连接：_pool is None，走 _close_partial，无异常
    assert f._pool is None
    assert f._browser is None
    assert f._pw is None


class _RetryFastShot:
    """第一次 capture 失败、第二次成功，用于验证 _page_url 过期后的刷新重试。"""

    def __init__(self):
        self._browser = object()
        self._ever_connected = True
        self.last_error = "未找到 URL 匹配的标签页"
        self.calls: list = []

    @property
    def connected(self):
        return True

    @property
    def ever_connected(self):
        return True

    def capture(self, url, path):
        self.calls.append(url)
        return len(self.calls) >= 2  # 第二次才成功


def test_try_fast_shot_refreshes_stale_page_url():
    d = BskDriver.__new__(BskDriver)
    d._fast_shot = _RetryFastShot()
    d._fast_shot_disabled = False
    d._fast_shot_error = None
    d._page_url = "https://old.example/"
    d._active_tab_url = lambda: "https://new.example/"  # type: ignore[attr-defined]

    assert d._try_fast_shot("x.png") is True
    assert d._page_url == "https://new.example/"
    assert d._fast_shot.calls == ["https://old.example/", "https://new.example/"]


def test_active_tab_url_prefers_active_tab():
    d = BskDriver.__new__(BskDriver)
    d.list_tabs = lambda: [  # type: ignore[attr-defined]
        {"tab_id": 1, "url": "https://a/", "active": False},
        {"tab_id": 2, "url": "https://b/", "active": True},
    ]
    assert d._active_tab_url() == "https://b/"


def test_active_tab_url_falls_back_to_first():
    d = BskDriver.__new__(BskDriver)
    d.list_tabs = lambda: [  # type: ignore[attr-defined]
        {"tab_id": 1, "url": "https://a/", "active": False},
    ]
    assert d._active_tab_url() == "https://a/"


def test_active_tab_url_empty_tabs():
    d = BskDriver.__new__(BskDriver)
    d.list_tabs = lambda: []  # type: ignore[attr-defined]
    assert d._active_tab_url() is None
