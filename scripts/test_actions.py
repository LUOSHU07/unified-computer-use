"""动作覆盖与关键边界实测。exit 0 = 全部通过；exit 1 = 有失败。"""
import contextlib
import glob
import io
import json
import os
import sys
import uuid

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

import ucu
import drivers.browser as browser_module
from protocol import ACTION_TYPES, Action, action_from_dict, action_to_dict
from runtime import UnifiedRuntime

WORK = os.path.join(SCRIPTS, "..", ".ucu-action-test")
failures = []


def check(label, fn):
    try:
        fn()
        print(f"[ OK ] {label}")
    except Exception as e:
        failures.append(label)
        print(f"[FAIL] {label}: {type(e).__name__}: {e}")


def expect_label(obs, expected, label):
    assert obs.text == expected, f"{label}: {obs.text!r} != {expected!r}"


def protocol_all_roundtrip():
    for t in ACTION_TYPES:
        a = Action(type=t, target="x", value="y", artifact="z", meta={"k": "v"})
        assert action_from_dict(action_to_dict(a)) == a, t


def doctor_rejects_missing_dependency():
    original = browser_module.find_browser
    stream = io.StringIO()
    try:
        def missing_browser():
            raise RuntimeError("simulated missing dependency")
        browser_module.find_browser = missing_browser
        with contextlib.redirect_stdout(stream):
            code = ucu._cmd_doctor(None)
    finally:
        browser_module.find_browser = original
    payload = json.loads(stream.getvalue())
    assert code == 1 and not payload["ok"], (code, payload)
    assert any(v.startswith("MISSING") for _, v in payload["checks"]), payload


def browser_suite(rt):
    page = "data:text/html,<title>actions-ok</title><input id='i' aria-label='name'><button id='b' onclick=\"window.clicks=(window.clicks||0)+1\">Save</button>"
    expect_label(rt.execute(Action(type="navigate", target=page)), "actions-ok", "title")
    snap = rt.execute(Action(type="snapshot"))
    assert len(snap.refs) >= 2, f"refs={len(snap.refs)}"
    first = snap.refs[0].id
    rt.execute(Action(type="click", target="role=button name=Save"))
    expect_label(rt.execute(Action(type="evaluate", value="window.clicks")), "1", "role click")
    rt.execute(Action(type="click", target="#b"))
    expect_label(rt.execute(Action(type="evaluate", value="window.clicks")), "2", "CSS click")
    rt.execute(Action(type="fill", target=first, value="abc"))
    expect_label(rt.execute(Action(type="read", target=first)), "abc", "read input")
    rt.execute(Action(type="press", value="Control+A"))
    rt.execute(Action(type="press", value="Backspace"))
    expect_label(rt.execute(Action(type="read", target=first)), "", "press")
    expect_label(rt.execute(Action(type="evaluate", value="document.title")), "actions-ok", "evaluate")
    expect_label(rt.execute(Action(type="read")), "actions-ok", "read title")
    shot = rt.execute(Action(type="screenshot", artifact=os.path.join(WORK, "shot.png")))
    assert os.path.isfile(shot.artifact), shot.artifact

    # 模拟网页自身/点击触发的页面切换；驱动未显式 navigate，也不能吞陈旧引用错误。
    rt.browser._page.goto("data:text/html,<p>external-navigation</p>")
    try:
        rt.execute(Action(type="read", target=first))
        raise AssertionError("外部导航后的旧 @eN read 被伪报成功")
    except Exception as e:
        assert not isinstance(e, AssertionError), str(e)

    # 导航后严禁按旧序号继续操作，必须重新 snapshot。
    rt.execute(Action(type="navigate", target="data:text/html,<p>next</p>"))
    try:
        rt.execute(Action(type="click", target=first))
        raise AssertionError("导航后的旧 @eN 未失效")
    except ValueError as e:
        assert "重新 snapshot" in str(e), str(e)

    # observe 已实现为结构化优先 + 视觉兜底；详细边界见 test_vision_fallback.py。
    rt.execute(Action(type="navigate", target="data:text/html,<input><button>B</button>"))
    obs = rt.execute(Action(type="observe"))
    assert obs.kind == "snapshot" and obs.meta["needs_vision"] is False, obs.meta


def human_suite(rt):
    hre = os.path.join(WORK, "hre")
    for f in glob.glob(os.path.join(hre, "*.json")):  # 清理上次残留，保证计数可复现
        os.remove(f)
    rt.control.handoff("agent")  # 复位控制权
    # borrow/request_help 走文件门：无响应超时 fail-closed。
    for action in (
        Action(type="borrow_confirm", target="edge"),
        Action(type="request_help", value="test-human-help"),
    ):
        action.meta = {"timeout": 0.3}
        try:
            rt.execute(action)
            raise AssertionError(f"{action.type} 未超时 fail-closed")
        except TimeoutError:
            pass
    # cooperate 走控制权通道：agent 让出控制权，无交还则超时，控制权仍在人工。
    try:
        rt.execute(Action(type="cooperate", value="shared-session", meta={"timeout": 0.3}))
        raise AssertionError("cooperate 未超时 fail-closed")
    except TimeoutError:
        pass
    assert rt.control.state() == "human", rt.control.state()
    rt.control.handoff("agent")  # 复位，避免影响后续 browser 动作
    # 文件门只有 borrow/request_help 落盘请求；cooperate 走控制权通道，不写 req 文件。
    reqs = glob.glob(os.path.join(hre, "req_*.json"))
    assert len(reqs) == 2, reqs
    types = {json.load(open(p, encoding="utf-8"))["type"] for p in reqs}
    assert types == {"borrow_confirm", "request_help"}, types


def desktop_suite(rt):
    note_name = f"ucu-owned-{uuid.uuid4().hex}.txt"
    note_path = os.path.join(WORK, note_name)
    with open(note_path, "w", encoding="utf-8"):
        pass  # 测试专用空文件；不触碰用户恢复的 Notepad 会话或已有文档。
    launch = rt.execute(Action(type="navigate", target=r"C:\Windows\System32\notepad.exe",
                               meta={"driver": "desktop", "class_name": "Notepad", "allow_reuse": True,
                                     "args": [note_path], "window_name": f"{note_name} - Notepad"}))
    # 绑定方式必须显式可查：pid / pid-child（进程身份可证）或
    # confirmed-exe-title（Win11 单实例记事本复用已有窗口时，标题=唯一文件名 + 同 exe + 唯一）。
    assert launch.meta.get("binding") in ("pid", "pid-child", "confirmed-exe-title"), launch.meta
    assert "owns_window" in launch.meta, launch.meta
    rt.execute(Action(type="fill", value="ucu-desktop-actions", meta={"driver": "desktop"}))
    back = rt.execute(Action(type="read", meta={"driver": "desktop"}))
    expect_label(back, "ucu-desktop-actions", "desktop read")
    snap = rt.execute(Action(type="snapshot", meta={"driver": "desktop"}))
    assert snap.refs, "Notepad 深层 snapshot 不应为空"
    for ref in snap.refs:
        ctrl = rt.desktop._resolve_ref(ref.id)
        assert ctrl.ControlTypeName == ref.extra["control_type"], ref.id
    # 选菜单/按钮做一个非破坏性 Invoke，不依赖硬编码名称或序号。
    clickable = next((r for r in snap.refs
                      if r.extra["control_type"] in ("MenuItemControl", "ButtonControl")), None)
    assert clickable is not None, f"无可点击 ref: {[r.kind for r in snap.refs]}"
    try:
        rt.execute(Action(type="fill", target=clickable.id, value="bad", meta={"driver": "desktop"}))
        raise AssertionError("菜单/按钮 fill 被伪报成功")
    except RuntimeError as e:
        assert "ValuePattern" in str(e), str(e)
    name_obs = rt.execute(Action(type="read", target=clickable.id, meta={"driver": "desktop"}))
    assert name_obs.meta.get("fallback") is True and name_obs.text == clickable.name
    rt.execute(Action(type="click", target=clickable.id, meta={"driver": "desktop"}))


def main():
    os.makedirs(WORK, exist_ok=True)
    check("12 种协议动作序列化往返", protocol_all_roundtrip)
    check("doctor 缺依赖必须 ok=false 且 exit=1", doctor_rejects_missing_dependency)
    rt = UnifiedRuntime(work_dir=WORK, headless=True)
    try:
        check("human request/borrow/cooperate 原语与默认拒绝", lambda: human_suite(rt))
        check("browser navigate/snapshot/fill/read/press/evaluate/screenshot + 旧引用失效", lambda: browser_suite(rt))
        check("desktop 新进程绑定/read-write/deep-ref-invoke", lambda: desktop_suite(rt))
    finally:
        rt.close()
    print(f"\n结果: {5-len(failures)} 通过, {len(failures)} 失败")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
