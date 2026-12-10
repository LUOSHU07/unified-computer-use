"""控制权通道实测：人工随时接管/交还、变更动作阻塞、旧快照失效、cooperate 让出与交还。exit 0 = 通过。"""
import argparse
import contextlib
import io
import os
import sys
import threading
import time

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

import ucu
from protocol import Action
from runtime import UnifiedRuntime

WORK = os.path.join(SCRIPTS, "..", ".ucu-handoff-test")
PAGE = "data:text/html,<button id='b'>B</button>"
failures = []


def check(label, fn):
    try:
        fn()
        print(f"[ OK ] {label}")
    except Exception as e:
        failures.append(label)
        print(f"[FAIL] {label}: {type(e).__name__}: {e}")


def main():
    os.makedirs(WORK, exist_ok=True)
    rt = UnifiedRuntime(work_dir=WORK, headless=True)
    rt.control.handoff("agent")
    try:
        def default_agent():
            assert rt.control.state() == "agent", rt.control.state()
        check("默认控制权为 agent", default_agent)

        def takeover_blocks_mutating():
            rt.execute(Action(type="navigate", target=PAGE))
            rt.execute(Action(type="snapshot"))  # 填充 @eN
            rt.control.handoff("human")          # 人工接管
            box: dict = {}

            def worker():
                try:
                    box["obs"] = rt.execute(Action(type="click", target="@e1",
                                                   meta={"control_timeout": 10}))
                except Exception as e:  # noqa: BLE001
                    box["exc"] = e

            t = threading.Thread(target=worker, daemon=True)
            t.start()
            time.sleep(0.5)
            assert t.is_alive(), "人工接管时 click 未阻塞"
            rt.control.handoff("agent")          # 人工交还
            t.join(5)
            assert not t.is_alive(), "交还后 click 未恢复"
            # 交还后旧快照已失效：@e1 报"重新 snapshot"，迫使 agent 重新观察
            assert isinstance(box.get("exc"), ValueError), box
            assert "重新 snapshot" in str(box["exc"]), box
        check("人工接管阻塞 click、交还后失效旧引用", takeover_blocks_mutating)

        def readonly_proceeds_during_takeover():
            rt.control.handoff("human")
            read_obs = rt.execute(Action(type="read"))
            assert read_obs.kind == "text", read_obs
            snap = rt.execute(Action(type="snapshot"))
            assert snap.kind == "snapshot" and snap.refs, snap
            rt.control.handoff("agent")
        check("接管期间只读动作仍可执行", readonly_proceeds_during_takeover)

        def cooperate_yields_and_returns_note():
            rt.control.handoff("agent")
            box: dict = {}

            def worker():
                try:
                    box["obs"] = rt.execute(Action(type="cooperate", value="共享会话",
                                                   meta={"timeout": 10}))
                except Exception as e:  # noqa: BLE001
                    box["exc"] = e

            t = threading.Thread(target=worker, daemon=True)
            t.start()
            time.sleep(0.5)
            assert rt.control.state() == "human", "cooperate 未让出控制权"
            rt.control.handoff("agent", note="人工已完成登录")
            t.join(5)
            assert not t.is_alive(), "cooperate 未在交还后返回"
            obs = box["obs"]
            assert obs.kind == "cooperate" and obs.text == "人工已完成登录", box
        check("cooperate 让出控制权、交还后带回人工 note", cooperate_yields_and_returns_note)

        def handoff_cli_writes_control():
            args = argparse.Namespace(workdir=WORK, to="human", note="cli-note")
            with contextlib.redirect_stdout(io.StringIO()):
                code = ucu._cmd_handoff(args)
            assert code == 0
            assert rt.control.state() == "human", rt.control.state()
            rt.control.handoff("agent")
        check("ucu handoff CLI 写控制权文件", handoff_cli_writes_control)
    finally:
        rt.close()
    print(f"\n结果: {5-len(failures)} 通过, {len(failures)} 失败")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
