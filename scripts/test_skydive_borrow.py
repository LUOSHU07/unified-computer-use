"""借鉴 Skydive 交互机制的回归测试（纯逻辑，不启动真实浏览器/桌面）。

覆盖：
- 高危动作运行时人工门：click 目标名命中高风险词时先走 request_help，拒绝则不下发；
- 画面版本绑定：动作携带 meta.version 时，页面变化或版本过期即抛 StaleSnapshotError；
- 动作后 changed 回执（click/fill/press）；
- 密码框只读掩码，不回传明文；
- 人工 `ucu stop`：终止未决人工门等待、拒绝后续动作，`handoff --to agent` 恢复；
- `ucu run --dry-run`：只校验回显，不创建运行时、不派发。
"""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import types
from unittest import mock

import pytest

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

from drivers.guard import StaleSnapshotError, destructive_keyword  # noqa: E402
from protocol import Action  # noqa: E402
from runtime import UnifiedRuntime  # noqa: E402


# ---------- 高危动作关键词 / 标签提取 ----------

def test_destructive_keyword_matches_and_misses():
    assert destructive_keyword("清空并覆盖 LIMS 库存主库") == "清空"
    assert destructive_keyword("删除所选记录") == "删除"
    assert destructive_keyword("格式化磁盘") == "格式化"
    assert destructive_keyword("Submit order") == "submit"
    assert destructive_keyword("Delete all records") == "delete"
    for safe in ("Save", "取消", "查看库存", "Information", "Sender detail", "Format", ""):
        assert destructive_keyword(safe) is None, safe


def test_label_of_browser_bsk_desktop():
    from drivers.browser import BrowserDriver
    from drivers.bsk import BskDriver
    from drivers.desktop import DesktopDriver

    page = _FakePage('- button "Save" [ref=e1]\n- button "清空并覆盖 LIMS 库存主库" [ref=e2]')
    b = BrowserDriver.__new__(BrowserDriver)
    b._page = page
    b._aria_refs = []
    b._snapshot_cache = None
    b._snapshot(Action(type="snapshot"))
    assert b.label_of("@e1") == "Save"
    assert b.label_of("@e2") == "清空并覆盖 LIMS 库存主库"
    assert b.label_of("role=button name=提交") == "提交"
    assert b.label_of("#b") == "#b"
    # CSS 选择器：解析到可见文本时按文本判定，避免用选择器绕过高危门
    page.inner_text = "清空并覆盖 LIMS 库存主库"
    assert b.label_of("#danger") == "清空并覆盖 LIMS 库存主库"

    k = BskDriver.__new__(BskDriver)
    k._refs = [("e1", "button", "删除库存")]
    k._ref_identities = {"e1": ("button", "删除库存")}
    assert k.label_of("@e1") == "删除库存"

    d = DesktopDriver.__new__(DesktopDriver)
    d._refs = {"@e1": types.SimpleNamespace(Name="清空并覆盖 LIMS 库存主库")}
    assert d.label_of("@e1") == "清空并覆盖 LIMS 库存主库"


# ---------- 运行时高危动作门 ----------

def _rt():
    rt = UnifiedRuntime.__new__(UnifiedRuntime)
    rt._browser = mock.Mock()
    rt._browser_kwargs = {}
    rt.desktop = mock.Mock()
    rt.human = mock.Mock()
    rt.control = mock.Mock()
    rt.control.wait_agent.return_value = (False, "")
    rt._borrow_authorized = True
    return rt


def test_destructive_click_requires_human_approval():
    rt = _rt()
    rt._browser.label_of.return_value = "清空并覆盖 LIMS 库存主库"
    rt.human.execute.return_value = mock.Mock()
    rt.execute(Action(type="click", target="@e2"))
    assert rt.human.execute.call_count == 1, "高危 click 必须先过人工门"
    act = rt.human.execute.call_args[0][0]
    assert act.type == "request_help" and "清空" in act.target
    assert rt._browser.execute.call_count == 1, "批准后放行点击"


def test_destructive_click_denied_does_not_dispatch():
    rt = _rt()
    rt._browser.label_of.return_value = "Delete all records"
    rt.human.execute.side_effect = PermissionError("人工拒绝协助")
    with pytest.raises(PermissionError, match="高危动作未获人工批准"):
        rt.execute(Action(type="click", target="@e2"))
    assert rt._browser.execute.call_count == 0, "拒绝后不得点击"


def test_destructive_gate_can_be_disabled_by_host(monkeypatch):
    monkeypatch.setenv("UUC_DANGER_GATE", "0")
    rt = _rt()
    rt._browser.label_of.return_value = "删除"
    rt.execute(Action(type="click", target="@e2"))
    assert rt.human.execute.call_count == 0
    assert rt._browser.execute.call_count == 1


def test_safe_click_not_gated():
    rt = _rt()
    rt._browser.label_of.return_value = "Save"
    rt.execute(Action(type="click", target="@e1"))
    assert rt.human.execute.call_count == 0
    assert rt._browser.execute.call_count == 1


def test_confirm_timeout_null_falls_back_to_default():
    rt = _rt()
    rt._browser.label_of.return_value = "清空库存"
    rt.human.execute.side_effect = PermissionError("人工拒绝协助")
    with pytest.raises(PermissionError, match="高危动作未获人工批准"):
        rt.execute(Action(type="click", target="@e1", meta={"confirm_timeout": None}))
    act = rt.human.execute.call_args[0][0]
    assert act.meta["timeout"] == 300.0, act.meta


def test_takeover_precedence_over_destructive_prompt():
    """人工接管阻塞应先于高危确认请求：接管期间不应再弹 request_help。"""
    rt = _rt()
    rt._browser.label_of.return_value = "清空库存"
    rt.control.wait_agent.side_effect = PermissionError("人工已停止（ucu stop）")
    with pytest.raises(PermissionError, match="人工已停止"):
        rt.execute(Action(type="click", target="@e1"))
    assert rt.human.execute.call_count == 0
    assert rt._browser.execute.call_count == 0


def test_control_timeout_null_falls_back():
    rt = _rt()
    rt._browser.label_of.return_value = "Save"
    rt.execute(Action(type="click", target="@e1", meta={"control_timeout": None}))
    assert rt.control.wait_agent.call_args.kwargs["timeout"] == 300.0


def test_bsk_borrow_auth_precedes_destructive_prompt():
    """未授权的借用标签页直接拒绝，不应先弹高危确认。"""
    rt = _rt()
    rt._borrow_authorized = False
    drv = mock.Mock()
    drv._borrowed_tab = 42
    drv.label_of = mock.Mock(return_value="清空库存")
    rt._bsk = drv
    with pytest.raises(PermissionError, match="borrow_confirm"):
        rt.execute(Action(type="click", target="@e1", meta={"driver": "bsk"}))
    assert rt.human.execute.call_count == 0
    assert drv.execute.call_count == 0


def test_cdp_borrow_denied_not_prompted_twice(monkeypatch):
    """--cdp 接管被拒时，高危 click 不得吞掉 borrow 拒绝再重复弹一次门。"""
    import runtime as runtime_mod
    rt = UnifiedRuntime.__new__(UnifiedRuntime)
    rt._browser = None
    rt._browser_kwargs = {}
    rt.desktop = mock.Mock()
    rt.human = mock.Mock()
    rt.human.execute = mock.Mock(side_effect=PermissionError("人工拒绝借用"))
    rt.control = mock.Mock()
    rt.control.wait_agent.return_value = (False, "")
    rt._cdp_url = "http://127.0.0.1:9222"
    rt._cdp_authorized = False
    created = []
    monkeypatch.setattr(runtime_mod, "BrowserDriver", lambda **kw: created.append(kw))
    with pytest.raises(PermissionError, match="borrow_confirm"):
        rt.execute(Action(type="click", target="清空库存"))
    assert rt.human.execute.call_count == 1, "拒绝借用只应答一次，不应重复弹门"
    assert created == [], "未获批准不得创建 CDP 连接"


# ---------- 画面版本绑定 / changed 回执 / 密码掩码 ----------

class _FakeLocator:
    def __init__(self, page):
        self.page = page

    @property
    def first(self):
        return self

    def count(self):
        return 1

    def get_attribute(self, name, timeout=None):
        return self.page.attrs.get(name)

    def click(self):
        self.page.clicked += 1
        self.page.snap = self.page.snap_after_click
        for dl in self.page.downloads_on_click:
            for fn in list(self.page.listeners.get("download", [])):
                fn(dl)

    def fill(self, value):
        self.page.filled = value

    def inner_text(self, timeout=None):
        return self.page.inner_text

    def evaluate(self, js):
        if "tagName" in js:
            return self.page.tag
        if "type" in js:
            return self.page.typ
        raise AssertionError(js)

    def input_value(self):
        return self.page.value


class _FakePage:
    def __init__(self, snap, snap_after_click=None):
        self.snap = snap
        self.snap_after_click = snap if snap_after_click is None else snap_after_click
        self.url = "http://127.0.0.1/fake"
        self._title = "fake"
        self.clicked = 0
        self.filled = None
        self.inner_text = ""
        self.attrs = {}
        self.tag = "input"
        self.typ = "text"
        self.value = ""
        self.listeners = {}
        self.downloads_on_click = []

    def on(self, event, handler):
        self.listeners.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        items = self.listeners.get(event, [])
        if handler in items:
            items.remove(handler)

    def wait_for_timeout(self, ms):
        return None

    def aria_snapshot(self, mode="ai"):
        return self.snap

    def title(self):
        return self._title

    def locator(self, selector):
        return _FakeLocator(self)


def _browser_drv(page):
    from drivers.browser import BrowserDriver

    drv = BrowserDriver.__new__(BrowserDriver)
    drv._page = page
    drv._aria_refs = []
    drv._snapshot_cache = None
    return drv


def test_version_guard_rejects_stale_or_outdated():
    page = _FakePage('- button "Save" [ref=e1]')
    drv = _browser_drv(page)
    v1 = drv._snapshot(Action(type="snapshot")).meta["version"]
    # 未变化且 version 正确：放行
    drv._verify_version(Action(type="click", target="@e1", meta={"version": v1}))
    # 旧/错误 version：拒绝并提示重新 snapshot
    with pytest.raises(StaleSnapshotError, match="重新 snapshot"):
        drv._verify_version(Action(type="click", target="@e1", meta={"version": "deadbeef0000"}))
    # 页面变化：同样的 version 立刻失效
    page.snap = '- button "Save" [ref=e1]\n- button "Extra" [ref=e2]'
    with pytest.raises(StaleSnapshotError, match="已变化"):
        drv._verify_version(Action(type="click", target="@e1", meta={"version": v1}))
    # 不带 version：保持原行为，不校验
    drv._verify_version(Action(type="click", target="@e1"))


def test_click_reports_changed():
    page = _FakePage('- button "Save" [ref=e1]',
                     snap_after_click='- button "Saved" [ref=e1]')
    drv = _browser_drv(page)
    obs = drv._click(Action(type="click", target="#b"))
    assert obs.meta["changed"] is True and page.clicked == 1


def test_click_reports_unchanged():
    page = _FakePage('- button "Save" [ref=e1]')
    drv = _browser_drv(page)
    obs = drv._click(Action(type="click", target="#b"))
    assert obs.meta["changed"] is False


def test_fill_and_press_report_changed():
    page = _FakePage('- textbox "name" [ref=e1]')
    page.snap_after_click = page.snap  # fill 本身不触发 aria 变化（值不在 aria 树）
    drv = _browser_drv(page)
    obs = drv._fill(Action(type="fill", target="#i", value="abc"))
    assert obs.meta["changed"] is False and page.filled == "abc"

    page.keyboard = types.SimpleNamespace(press=lambda k: setattr(page, "snap", '- button "x" [ref=e2]'))
    obs2 = drv._press(Action(type="press", value="Enter"))
    assert obs2.meta["changed"] is True


def test_password_read_is_masked():
    page = _FakePage('- textbox "pw" [ref=e1]')
    page.tag = "input"
    page.typ = "password"
    page.value = "s3cret"
    drv = _browser_drv(page)
    obs = drv._read(Action(type="read", target="#pw"))
    assert obs.text == "••••••" and obs.meta.get("redacted") is True
    assert "s3cret" not in obs.text


# ---------- click 触发的下载落盘 ----------

class _FakeDownload:
    def __init__(self, name, content="lot,drift\n"):
        self.suggested_filename = name
        self.content = content

    def save_as(self, path):
        pathlib.Path(path).write_text(self.content, encoding="utf-8")


def test_click_saves_downloads_and_reports_paths(tmp_path):
    page = _FakePage('- link "导出异常批号草稿 CSV（只读安全）" [ref=e1]')
    page.downloads_on_click = [_FakeDownload("flagged_lots_draft.csv"), _FakeDownload("flagged_lots_draft.csv")]
    drv = _browser_drv(page)
    drv._download_dir = str(tmp_path / "downloads")
    obs = drv._click(Action(type="click", target="#dl"))
    files = obs.meta.get("downloads") or []
    assert [os.path.basename(p) for p in files] == ["flagged_lots_draft.csv", "flagged_lots_draft-1.csv"]
    assert pathlib.Path(files[0]).read_text(encoding="utf-8") == "lot,drift\n"
    # 监听在点击后移除，且普通 click 不带 downloads 字段
    assert page.listeners.get("download") == []
    page.downloads_on_click = []
    obs2 = drv._click(Action(type="click", target="#b"))
    assert "downloads" not in obs2.meta


def test_observe_min_structured_elements_null_falls_back():
    """observe 的 min_structured_elements=null 不应在与 int 比较时抛 TypeError。"""
    page = _FakePage('- button "Save" [ref=e1]')
    page.evaluate = lambda js, sel=None: {  # noqa: ARG005
        "visible_interactives": 5, "canvas_count": 1,
        "canvas_area_ratio": 0.5, "body_text_length": 10,
    }
    drv = _browser_drv(page)
    obs = drv._observe(Action(type="observe", meta={"min_structured_elements": None}))
    assert obs.meta["observation_source"] == "structured"


# ---------- 人工 stop ----------

def test_control_stop_and_handoff(tmp_path):
    from control import ControlChannel

    ch = ControlChannel(str(tmp_path))
    assert ch.stop_requested() is False
    ch.request_stop("user pressed Esc")
    assert ch.stop_requested() is True and ch.state() == "human"
    with pytest.raises(PermissionError, match="人工已停止"):
        ch.wait_agent(timeout=5)
    ch.handoff("agent")
    assert ch.stop_requested() is False
    assert ch.wait_agent(timeout=1) == (False, "")


def test_runtime_rejects_actions_after_stop():
    rt = _rt()
    rt.control.stop_requested = mock.Mock(return_value=True)
    with pytest.raises(PermissionError, match="人工已停止"):
        rt.execute(Action(type="read"))
    assert rt._browser.execute.call_count == 0


def test_human_gate_aborts_on_stop(tmp_path):
    from control import ControlChannel
    from human import HumanInTheLoop

    ch = ControlChannel(str(tmp_path))
    h = HumanInTheLoop(str(tmp_path), control=ch)
    ch.request_stop()
    with pytest.raises(PermissionError, match="人工已停止"):
        h.execute(Action(type="borrow_confirm", target="edge", meta={"timeout": 5}))


# ---------- CLI: dry-run / stop ----------

def _load_ucu():
    spec = importlib.util.spec_from_file_location(
        "ucu_skydive_test", os.path.join(SCRIPTS, "ucu.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_cli_dry_run_does_not_touch_runtime(tmp_path):
    ucu = _load_ucu()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ucu.main(["run", "--dry-run", "--workdir", str(tmp_path),
                       "--json", '{"type":"click","target":"@e2"}'])
    payload = json.loads(buf.getvalue().strip())
    assert rc == 0 and payload["ok"] is True
    obs = payload["observation"]
    assert obs["meta"]["dry_run"] is True
    assert obs["meta"]["action"]["target"] == "@e2"
    assert not (tmp_path / "control.json").exists(), "dry-run 不应创建运行时文件"


def test_cli_stop_then_handoff(tmp_path):
    ucu = _load_ucu()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc1 = ucu.main(["stop", "--workdir", str(tmp_path), "--note", "Esc"])
        rc2 = ucu.main(["handoff", "--workdir", str(tmp_path), "--to", "agent"])
    assert rc1 == 0 and rc2 == 0
    from control import ControlChannel
    ch = ControlChannel(str(tmp_path))
    assert ch.state() == "agent" and ch.stop_requested() is False
