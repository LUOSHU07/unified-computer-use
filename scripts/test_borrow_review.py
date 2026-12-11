"""按「有头 + 借用登录态 + 可随时人机协作」修复后的验证。

- Bug1 已修：bsk 后端变更动作在人工接管时阻塞、交还后失效旧引用。
- Bug2 已修：会话被外部结束时清空 _borrowed_tab。
- Bug3 已修：借用成功后 select/snapshot 失败会归还标签，不残留不一致状态。
- Bug4 待决策：attach_page 直接 borrow（bsk 浏览器弹窗确认），未前置 human 层
  borrow_confirm 文件门（设计上「软门」，是否强制需产品确认）。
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
    return rt


def test_bsk_mutating_checks_takeover():
    """bsk 变更动作检查控制权（wait_agent 被调用）。"""
    rt = _mk_rt()
    bsk_drv = mock.Mock()
    rt._bsk = bsk_drv
    rt.execute(Action(type="click", target="@e1", meta={"driver": "bsk"}))
    assert rt.control.wait_agent.call_count == 1, "bsk 变更动作应检查控制权"


def test_bsk_takeover_invalidates_snapshot():
    """人工接管又交还后，bsk 失效旧引用（迫使重新 snapshot）。"""
    rt = _mk_rt()
    bsk_drv = mock.Mock()
    rt._bsk = bsk_drv
    rt.control.wait_agent.return_value = (True, "")
    rt.execute(Action(type="click", target="@e1", meta={"driver": "bsk"}))
    assert bsk_drv.invalidate_snapshot.call_count == 1, "交还后应失效旧引用"


def test_bsk_readonly_no_takeover_check():
    """只读动作（read/snapshot/screenshot）不阻塞，也不失效引用。"""
    rt = _mk_rt()
    bsk_drv = mock.Mock()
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


def test_bug4_attach_requires_borrow_confirm():
    """Bug4 修复：attach_bsk_page 借用前先过 borrow_confirm 授权门。"""
    rt = _mk_rt()
    bsk_drv = mock.Mock()
    bsk_drv._window_mode = "borrow"
    bsk_drv.attach_page = mock.Mock(return_value={"mode": "borrow", "tab_id": 42})
    rt._bsk = bsk_drv
    rt.human.execute.return_value = mock.Mock()  # 人工 approve
    rt.attach_bsk_page("http://x/")
    assert rt.human.execute.call_count == 1, "借用前应先过 borrow_confirm"
    assert bsk_drv.attach_page.call_count == 1, "approve 后应继续借用"


def test_bug4_borrow_denied_falls_back_own():
    """Bug4 修复：borrow_confirm 被拒/超时则降级自有窗口，绝不静默借用。"""
    rt = _mk_rt()
    bsk_drv = mock.Mock()
    bsk_drv._window_mode = "borrow"
    bsk_drv.attach_page = mock.Mock(return_value={"mode": "own"})
    rt._bsk = bsk_drv
    rt.human.execute.side_effect = PermissionError("人工拒绝借用")
    rt.attach_bsk_page("http://x/")
    _, kwargs = bsk_drv.attach_page.call_args
    assert kwargs["prefer_borrow"] is False, "拒绝后应降级自有窗口"


def test_attach_page_direct_borrow_todo():
    """attach_page 自身仍直接 borrow（bsk 浏览器弹窗是执行确认）；授权门已前移到 runtime。"""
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
