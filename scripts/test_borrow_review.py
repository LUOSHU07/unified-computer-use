"""按「有头 + 借用登录态 + 可随时人机协作」修复后的验证。

- Bug1 已修：bsk 后端变更动作在人工接管时阻塞、交还后失效旧引用。
- Bug2 已修：会话被外部结束时清空 _borrowed_tab。
- Bug3 已修：借用成功后 select/snapshot 失败会归还标签，不残留不一致状态。
- Bug4 已修（强制）：attach_bsk_page 借用前必须通过运行时 borrow_confirm 人工门；
  未通过时 fail-closed 降级自有窗口；未经授权操作已借用标签页会被拒绝。
"""
import os
import sys
from unittest import mock

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

from protocol import Action
from runtime import UnifiedRuntime


def _mk_rt():
    rt = UnifiedRuntime.__new__(UnifiedRuntime)
    rt._bsk = None
    rt._browser = mock.Mock()
    rt._browser_kwargs = {}
    rt.desktop = mock.Mock()
    rt.human = mock.Mock()
    rt.control = mock.Mock()
    rt.control.wait_agent.return_value = (False, "")
    rt._borrow_authorized = False
    return rt


def _mk_bsk_mock(mode="borrow", borrowed=None):
    drv = mock.Mock()
    drv._window_mode = mode
    drv._borrowed_tab = borrowed
    drv._borrow_timeout = 5.0
    return drv


def test_bsk_mutating_checks_takeover():
    """bsk 变更动作检查控制权（wait_agent 被调用）。"""
    rt = _mk_rt()
    bsk_drv = _mk_bsk_mock(borrowed=None)
    rt._bsk = bsk_drv
    rt.execute(Action(type="click", target="@e1", meta={"driver": "bsk"}))
    assert rt.control.wait_agent.call_count == 1, "bsk 变更动作应检查控制权"


def test_bsk_takeover_invalidates_snapshot():
    """人工接管又交还后，bsk 失效旧引用（迫使重新 snapshot）。"""
    rt = _mk_rt()
    bsk_drv = _mk_bsk_mock(borrowed=None)
    rt._bsk = bsk_drv
    rt.control.wait_agent.return_value = (True, "")
    rt.execute(Action(type="click", target="@e1", meta={"driver": "bsk"}))
    assert bsk_drv.invalidate_snapshot.call_count == 1, "交还后应失效旧引用"


def test_bsk_readonly_no_takeover_check():
    """只读动作（read/snapshot/screenshot）不阻塞，也不失效引用。"""
    rt = _mk_rt()
    bsk_drv = _mk_bsk_mock(borrowed=None)
    rt._bsk = bsk_drv
    rt.execute(Action(type="read", meta={"driver": "bsk"}))
    assert rt.control.wait_agent.call_count == 0, "只读动作不应检查控制权"


def test_playwright_mutating_checks_takeover():
    """对照：Playwright 后端同样检查控制权。"""
    rt = _mk_rt()
    rt.execute(Action(type="click", target="@e1"))
    assert rt.control.wait_agent.call_count == 1


def test_borrow_confirm_is_human_gate():
    """borrow_confirm 是文件通道人工门（超时 fail-closed）。"""
    from human import HumanInTheLoop
    import tempfile
    h = HumanInTheLoop(tempfile.mkdtemp())
    try:
        h.execute(Action(type="borrow_confirm", target="edge", meta={"timeout": 0.2}))
        raise AssertionError("borrow_confirm 超时应 fail-closed")
    except TimeoutError:
        pass


def _mk_bsk():
    from drivers.bsk import BskDriver
    d = BskDriver.__new__(BskDriver)
    d._window_mode = "borrow"
    d._borrowed_tab = None
    d._borrow_timeout = 60.0
    d._session_id = "s1"
    d._context_id = None
    d._observation_id = None
    d._refs = []
    d._primary_tab = None
    d._control_policy = None
    d.find_user_tabs = mock.Mock(return_value=[{"tab_id": 42}])
    return d


def test_bug3_borrow_ok_snapshot_fail_releases():
    """Bug3 修复：borrow 成功后 select/snapshot 失败，必须归还标签并明确报告。"""
    d = _mk_bsk()
    d.borrow = mock.Mock(return_value={"ok": True})
    d.select_tab = mock.Mock(side_effect=RuntimeError("select failed"))
    d.release_page = mock.Mock(return_value={"returned": True, "tab_id": 42})
    d.execute = mock.Mock(return_value=mock.Mock(refs=[], text=""))
    from drivers.bsk import BskError
    # select_tab 抛 BskError 才会进入 except 分支
    d.select_tab = mock.Mock(side_effect=BskError("select failed"))
    r = d.attach_page("http://x/")
    assert d.release_page.call_count == 1, "借用成功但快照失败应归还标签"
    assert "已归还" in r["reason"], r
    assert r["mode"] == "own", "归还后按自有窗口返回"


def test_attach_bsk_page_requires_borrow_confirm():
    """运行时强制门：attach_bsk_page 在借用前必须调用 borrow_confirm。"""
    rt = _mk_rt()
    rt.human.execute = mock.Mock(return_value=mock.Mock(decision="approve"))
    bsk_drv = _mk_bsk_mock(mode="borrow", borrowed=None)
    bsk_drv.attach_page = mock.Mock(return_value={"mode": "borrow"})
    rt._bsk = bsk_drv
    rt.attach_bsk_page("http://x/")
    assert rt.human.execute.call_count == 1, "借用前必须经 borrow_confirm 人工门"
    action = rt.human.execute.call_args[0][0]
    assert action.type == "borrow_confirm", action
    assert bsk_drv.attach_page.call_count == 1, "确认后进入 attach_page"
    assert rt._borrow_authorized is True


def test_attach_bsk_page_denied_falls_back_own():
    """borrow_confirm 拒绝/超时 → fail-closed，不借用，降级自有窗口。"""
    rt = _mk_rt()
    rt.human.execute = mock.Mock(side_effect=PermissionError("人工拒绝借用"))
    bsk_drv = _mk_bsk_mock(mode="auto", borrowed=None)
    bsk_drv.attach_page = mock.Mock(return_value={"mode": "own"})
    rt._bsk = bsk_drv
    res = rt.attach_bsk_page("http://x/")
    assert bsk_drv.attach_page.call_count == 1
    kwargs = bsk_drv.attach_page.call_args.kwargs
    assert kwargs.get("prefer_borrow") is False, "拒绝后必须禁止借用"
    assert "borrow_denied" in res and res["mode"] == "own", res
    assert rt._borrow_authorized is False


def test_borrowed_action_requires_runtime_authorization():
    """已借用标签页但未获 borrow_confirm 授权时，运行时直接拒绝动作。"""
    rt = _mk_rt()
    bsk_drv = _mk_bsk_mock(mode="borrow", borrowed=42)
    rt._bsk = bsk_drv
    try:
        rt.execute(Action(type="click", target="@e1", meta={"driver": "bsk"}))
        raise AssertionError("未授权操作借用标签页应被拒绝")
    except PermissionError as e:
        assert "borrow_confirm" in str(e)
    rt._borrow_authorized = True
    rt.execute(Action(type="read", target="@e1", meta={"driver": "bsk"}))
    assert bsk_drv.execute.call_count == 1, "授权后放行"


def test_attach_page_direct_borrow_todo():
    """attach_page 直接 borrow，人工确认由 bsk 浏览器弹窗承载。"""
    d = _mk_bsk()
    d.borrow = mock.Mock(return_value={"ok": True})
    d.select_tab = mock.Mock(return_value={"ok": True})
    d.execute = mock.Mock(return_value=mock.Mock(refs=[], text=""))
    d.attach_page("http://x/")
    assert d.borrow.call_count == 1


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"[ OK ] {t.__name__}")
        except AssertionError as e:
            print(f"[FAIL] {t.__name__}: {e}")
            failed += 1
        except Exception as e:
            print(f"[ERR ] {t.__name__}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n{len(tests)-failed} 通过 / {len(tests)} 项")
    sys.exit(1 if failed else 0)
