"""按 2026-12-24 评测复评意见补齐的回归测试（纯逻辑，不依赖真实浏览器/桌面窗口）。

覆盖：
- 受限沙箱临时目录：TMP/TEMP/TMPDIR 与 macOS 的 MAC_CHROMIUM_TMPDIR 一并指向受控目录；
- 无系统浏览器时回退 Playwright 自带 Chromium（不传 executable_path）；
- --cdp 接管外部浏览器前的运行时强制人工门 borrow_confirm（批准/拒绝/未授权动作）；
- daemon 的 CDP 快通道默认关闭，需显式 UUC_FAST_SHOT=1，且人工接管时不预热。
"""
import os
import sys
import types
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import runtime as runtime_mod  # noqa: E402
from protocol import Action  # noqa: E402
from runtime import UnifiedRuntime  # noqa: E402


# ---- 浏览器临时目录 / 自带 Chromium 回退 ----

def test_apply_temp_env_sets_mac_chromium_tmpdir(monkeypatch, tmp_path):
    from drivers.browser import _apply_temp_env

    env = dict(os.environ)
    monkeypatch.setattr(os, "environ", env)
    target = str(tmp_path / "tmp")
    _apply_temp_env(target)
    for key in ("TMP", "TEMP", "TMPDIR", "MAC_CHROMIUM_TMPDIR"):
        assert env[key] == target, key


def test_browser_falls_back_to_bundled_chromium(monkeypatch, tmp_path):
    """系统没有 Edge/Chrome 时，用 Playwright 自带 Chromium（不带 executable_path）。"""
    from drivers import browser as bmod

    env = dict(os.environ)
    monkeypatch.setattr(os, "environ", env)  # 测后还原，避免污染后续用例
    launched = {}

    class _Page:
        pass

    class _Browser:
        def new_page(self):
            return _Page()

    class _Chromium:
        def launch(self, **kwargs):
            launched.update(kwargs)
            return _Browser()

    class _PW:
        chromium = _Chromium()

        def stop(self):
            launched["stopped"] = True

    monkeypatch.setattr(bmod, "sync_playwright",
                        lambda: types.SimpleNamespace(start=lambda: _PW()))
    monkeypatch.setattr(bmod, "find_browser",
                        lambda: (_ for _ in ()).throw(FileNotFoundError("无系统浏览器")))

    drv = bmod.BrowserDriver(str(tmp_path / "tmp"))
    assert "executable_path" not in launched, "回退路径不应传 executable_path"
    assert launched.get("headless") is True
    assert isinstance(drv._page, _Page)
    assert env["MAC_CHROMIUM_TMPDIR"] == str(tmp_path / "tmp")


def test_browser_reports_actionable_error_when_bundled_missing(monkeypatch, tmp_path):
    """系统浏览器与自带 Chromium 都不可用时，报错要给出可执行的修复命令。"""
    from drivers import browser as bmod

    monkeypatch.setattr(os, "environ", dict(os.environ))
    class _Chromium:
        def launch(self, **kwargs):
            raise RuntimeError("Executable doesn't exist")

    class _PW:
        chromium = _Chromium()

        def stop(self):
            pass

    monkeypatch.setattr(bmod, "sync_playwright",
                        lambda: types.SimpleNamespace(start=lambda: _PW()))
    monkeypatch.setattr(bmod, "find_browser",
                        lambda: (_ for _ in ()).throw(FileNotFoundError("无系统浏览器")))

    with pytest.raises(RuntimeError, match="playwright install chromium"):
        bmod.BrowserDriver(str(tmp_path / "tmp"))


# ---- --cdp 运行时强制人工门 ----

def _rt_for_cdp(cdp_url="http://127.0.0.1:9222"):
    rt = UnifiedRuntime.__new__(UnifiedRuntime)
    rt._browser = None
    rt._browser_kwargs = {}
    rt.human = mock.Mock()
    rt.control = mock.Mock()
    rt.control.wait_agent.return_value = (False, "")
    rt._cdp_url = cdp_url
    rt._cdp_authorized = False
    return rt


def test_cdp_attach_requires_borrow_confirm(monkeypatch):
    rt = _rt_for_cdp()
    rt.human.execute = mock.Mock(return_value=mock.Mock(decision="approve"))
    fake_drv = object()
    monkeypatch.setattr(runtime_mod, "BrowserDriver", lambda **kw: fake_drv)

    assert rt.browser is fake_drv
    action = rt.human.execute.call_args[0][0]
    assert action.type == "borrow_confirm"
    assert action.target == "cdp:http://127.0.0.1:9222"
    assert rt._cdp_authorized is True


def test_cdp_attach_denied_fails_closed(monkeypatch):
    rt = _rt_for_cdp()
    rt.human.execute = mock.Mock(side_effect=PermissionError("人工拒绝借用"))
    created = []
    monkeypatch.setattr(runtime_mod, "BrowserDriver", lambda **kw: created.append(kw))

    with pytest.raises(PermissionError, match="borrow_confirm"):
        rt.browser
    assert created == [], "未获人工批准不得创建 CDP 连接"
    assert rt._cdp_authorized is False
    assert rt._browser is None


def test_cdp_execute_without_authorization_raises():
    rt = _rt_for_cdp()
    rt._browser = mock.Mock()
    with pytest.raises(PermissionError, match="borrow_confirm"):
        rt.execute(Action(type="read"))
    assert rt._browser.execute.call_count == 0, "未授权时不得向已接管的浏览器派发动作"


def test_non_cdp_runtime_not_blocked():
    """未传 --cdp 时沿用原有浏览器路径，不触发 borrow_confirm。"""
    rt = UnifiedRuntime.__new__(UnifiedRuntime)
    rt._browser = mock.Mock()
    rt.control = mock.Mock()
    rt.control.wait_agent.return_value = (False, "")
    rt.execute(Action(type="read"))
    assert rt._browser.execute.call_count == 1


# ---- daemon fast_shot 默认关闭、人工接管时不预热 ----

def test_prewarm_fast_shot_off_by_default(monkeypatch):
    from daemon import _prewarm_fast_shot

    monkeypatch.delenv("UUC_FAST_SHOT", raising=False)
    rt = mock.Mock()
    _prewarm_fast_shot(rt)
    assert rt._bsk_driver.call_count == 0


def test_prewarm_fast_shot_skips_when_human_in_control(monkeypatch):
    from daemon import _prewarm_fast_shot

    monkeypatch.setenv("UUC_FAST_SHOT", "1")
    rt = mock.Mock()
    rt.control.state.return_value = "human"
    _prewarm_fast_shot(rt)
    assert rt._bsk_driver.call_count == 0


def test_fast_shot_no_auto_approve_helpers():
    """不再保留自动点击「允许远程调试」对话框的代码。"""
    import drivers.fast_shot as fs

    assert not hasattr(fs, "approve_remote_debug_dialog")
    assert not hasattr(fs, "_auto_approve_enabled")


# ---- CLI 读取动作 JSON ----

def test_load_action_accepts_utf8_bom(tmp_path):
    """Windows 编辑器写出的带 BOM JSON 文件应能正常读取。"""
    import argparse
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "ucu_for_bom", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ucu.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    p = tmp_path / "action.json"
    p.write_bytes(b'\xef\xbb\xbf{"type": "snapshot"}')
    d = mod._load_action(argparse.Namespace(json_str=None, file=str(p)))
    assert d == {"type": "snapshot"}
