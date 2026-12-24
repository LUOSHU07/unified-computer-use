"""doctor 自检的回归测试（交接单 P1）。

覆盖：playwright 能 import 但缺 Page.get_by_ref 时必须报 MISSING，
而不是像修复前那样无条件 ok。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent


def _load_ucu():
    """按文件路径加载 scripts/ucu.py（它不是包）。"""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("ucu_under_test", SCRIPTS / "ucu.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _run_doctor(monkeypatch, page_cls) -> tuple[int, dict]:
    import playwright.sync_api as psa

    monkeypatch.setattr(psa, "Page", page_cls, raising=False)
    ucu = _load_ucu()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ucu._cmd_doctor(None)
    return rc, json.loads(buf.getvalue().strip())


def test_doctor_reports_missing_get_by_ref(monkeypatch):
    """playwright 装上了但没有该 API：doctor 必须失败并给出升级指引。"""

    class PageWithoutRef:
        pass

    rc, out = _run_doctor(monkeypatch, PageWithoutRef)
    assert rc == 1, "缺 get_by_ref 时 doctor 应返回非零"
    assert out["ok"] is False
    pw = dict(out["checks"])["playwright"]
    assert pw.startswith("MISSING get_by_ref"), pw
    assert "playwright>=1.65" in pw, "错误信息要给出可直接执行的修复命令"


def test_doctor_passes_when_api_present(monkeypatch):
    """带该 API 时正常通过，并打印版本号。"""

    class PageWithRef:
        def get_by_ref(self, ref):  # noqa: D102, ANN001
            return ref

    rc, out = _run_doctor(monkeypatch, PageWithRef)
    pw = dict(out["checks"])["playwright"]
    assert pw.startswith("ok "), pw
    assert len(pw) > 3, "应带出版本号"
    assert rc == 0


def test_resolve_error_is_actionable(monkeypatch):
    """browser._resolve 在缺 API 时应抛带指引的 RuntimeError，而非裸 AttributeError。"""

    from drivers import browser as bmod

    class FakePage:
        pass

    drv = bmod.BrowserDriver.__new__(bmod.BrowserDriver)
    drv._page = FakePage()
    drv._aria_refs = ["role=button[name='x']"]

    with pytest.raises(RuntimeError) as ei:
        drv._resolve("@e1")
    msg = str(ei.value)
    assert "get_by_ref" in msg
    assert "playwright>=1.65" in msg


def test_doctor_non_windows_skips_uiautomation(monkeypatch):
    """模拟 macOS：uiautomation 标记为平台不适用跳过，不阻塞 doctor 通过。"""

    class PageWithRef:
        def get_by_ref(self, ref):  # noqa: D102, ANN001
            return ref

    from drivers import browser as bmod

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        bmod, "find_browser",
        lambda: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    )
    rc, out = _run_doctor(monkeypatch, PageWithRef)
    checks = dict(out["checks"])
    assert checks["uiautomation"].startswith("skipped"), checks
    assert not checks["browser"].startswith("MISSING"), checks
    assert rc == 0


def test_doctor_bundled_chromium_fallback(monkeypatch):
    """系统未装 Edge/Chrome 但已装 Playwright 自带 Chromium 时，doctor 仍应通过。"""

    class PageWithRef:
        def get_by_ref(self, ref):  # noqa: D102, ANN001
            return ref

    from drivers import browser as bmod

    def _missing():
        raise FileNotFoundError("未找到 Edge/Chrome")

    monkeypatch.setattr(bmod, "find_browser", _missing)
    monkeypatch.setattr(bmod, "find_bundled_chromium",
                        lambda: "/opt/ms-playwright/chromium/chrome")
    rc, out = _run_doctor(monkeypatch, PageWithRef)
    checks = dict(out["checks"])
    assert checks["browser"].startswith("playwright bundled chromium"), checks
    assert rc == 0
