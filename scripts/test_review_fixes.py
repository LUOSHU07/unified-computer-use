"""完整审查后修复的回归测试（纯逻辑，不依赖浏览器/真实 UIA 窗口）。

覆盖：协议非 dict 输入、human timeout 类型安全、control fail-closed、
desktop 危险程序拒绝、desktop _read 无 ValuePattern 回退、browser 导航护栏。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from protocol import Action, action_from_dict  # noqa: E402
import human  # noqa: E402
from control import ControlChannel  # noqa: E402
from drivers.browser import BrowserDriver  # noqa: E402
from drivers.desktop import DesktopDriver  # noqa: E402
from drivers.guard import UnsafeNavigationError  # noqa: E402


# ---- 协议 ----

def test_action_from_dict_rejects_non_dict():
    with pytest.raises(ValueError, match="JSON 对象"):
        action_from_dict([])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="JSON 对象"):
        action_from_dict("navigate")  # type: ignore[arg-type]


# ---- human ----

def test_timeout_seconds_null_and_invalid_fallback():
    assert human._timeout_seconds(Action(type="request_help", meta={"timeout": None})) == 300.0
    assert human._timeout_seconds(Action(type="request_help", meta={"timeout": "abc"})) == 300.0
    assert human._timeout_seconds(Action(type="request_help", meta={"timeout": 5})) == 5.0


# ---- control ----

def test_control_read_corrupt_fails_closed(tmp_path):
    ch = ControlChannel.__new__(ControlChannel)  # 跳过 __init__，不自动建文件
    ch.path = str(tmp_path / "control.json")
    (tmp_path / "control.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(RuntimeError, match="读取失败"):
        ch._read()


def test_control_read_missing_defaults_agent(tmp_path):
    ch = ControlChannel.__new__(ControlChannel)
    ch.path = str(tmp_path / "control.json")
    assert ch._read()["controller"] == "agent"


def test_control_handoff_uses_unique_tmp(tmp_path):
    ch = ControlChannel.__new__(ControlChannel)
    ch.path = str(tmp_path / "control.json")
    ch.handoff("human")
    assert (tmp_path / "control.json").read_text(encoding="utf-8").count("human") >= 1
    # 固定共享临时名已改为唯一名，不应留下 control.json.tmp 这种共享残名
    assert not list(tmp_path.glob("control.json.tmp"))


# ---- desktop ----

def test_desktop_launch_rejects_dangerous_exe(monkeypatch):
    d = DesktopDriver()
    with pytest.raises(ValueError, match="拒绝启动"):
        d._launch(Action(type="navigate", target=r"C:\Windows\System32\cmd.exe"))


def test_desktop_read_no_valuepattern_falls_back_to_name():
    d = DesktopDriver()

    class _ButtonLike:
        Name = "确定"

    d._doc = lambda target=None: _ButtonLike()  # type: ignore[assignment]
    obs = d._read(Action(type="read"))
    assert obs.meta.get("fallback") is True
    assert obs.text == "确定"


def test_desktop_actions_without_window_raise_clear_error():
    d = DesktopDriver()  # 未 navigate，window 为 None
    with pytest.raises(RuntimeError, match="尚无桌面窗口"):
        d._fill(Action(type="fill", value="x"))


# ---- browser ----

def test_browser_navigate_guarded():
    b = BrowserDriver.__new__(BrowserDriver)

    class _Page:
        def goto(self, *a, **k):
            raise AssertionError("护栏应阻止到达 goto")

    b._page = _Page()
    with pytest.raises(UnsafeNavigationError):
        b._navigate(Action(type="navigate", target="https://ad.doubleclick.net/x"))


def test_browser_resolve_bad_ref_gives_friendly_error():
    b = BrowserDriver.__new__(BrowserDriver)
    b._aria_refs = []
    with pytest.raises(ValueError, match="非法引用"):
        b._resolve("@eabc")
