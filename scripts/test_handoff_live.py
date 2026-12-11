"""双向接手机制验证（自动，无需手动操作）。

脚本自己模拟「人工接管 → 验证阻塞 → 交还 → 验证失效引用」，
验证 Bug1 修复：bsk 变更动作在 control=human 时阻塞、交还后失效旧引用。
"""
import os
import sys
import threading
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

from protocol import Action
from runtime import UnifiedRuntime

WORK = os.path.join(SCRIPTS, "..", ".ucu-borrow-live-test")


def main() -> None:
    os.makedirs(WORK, exist_ok=True)
    os.environ["UUC_BSK_WINDOW_MODE"] = "borrow"
    rt = UnifiedRuntime(work_dir=WORK, headless=False)
    rt.control.handoff("agent")

    try:
        # 快照拿引用
        obs = rt.execute(Action(type="snapshot", meta={"driver": "bsk"}))
        refs = [r.id for r in obs.refs]
        print(f"[1] 快照到 {len(refs)} 个引用: {refs[:5]}", flush=True)
        if not refs:
            print("无引用，结束")
            return

        # 模拟人工接管：先 handoff 到 human
        rt.control.handoff("human")
        print("[2] 已接管（control=human），发起 click...", flush=True)

        box: dict = {}

        def worker():
            try:
                box["obs"] = rt.execute(Action(type="click", target=refs[0],
                                               meta={"driver": "bsk", "control_timeout": 90}))
            except Exception as e:  # noqa: BLE001
                box["exc"] = e

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        time.sleep(1.0)
        blocked = t.is_alive()
        print(f"[3] human 接管时 click 阻塞: {blocked} "
              f"{'✓ 正确（Bug1 修复生效）' if blocked else '✗ 未阻塞（Bug1 未生效）'}", flush=True)

        # 交还
        print("[4] 交还（control=agent）...", flush=True)
        rt.control.handoff("agent", note="交还")
        t.join(15)
        if t.is_alive():
            print("[5] ✗ 交还后 click 仍未恢复")
        else:
            exc = box.get("exc")
            if exc and "重新 snapshot" in str(exc):
                print("[5] ✓ 正确：交还后旧引用失效，agent 被迫重新 snapshot")
            elif exc:
                print(f"[5] 交还后 agent 报错: {type(exc).__name__}: {exc}")
            else:
                print("[5] agent 恢复并执行了动作（旧引用未失效）")
    finally:
        rt.control.handoff("agent")
        rt.close()
        print("测试结束")


if __name__ == "__main__":
    main()
