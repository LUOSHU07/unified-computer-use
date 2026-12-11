"""真实场景测试：有头 + 借用登录态 + 双向随时接手（自动化 + 文件轮询）。

借用目标：example.com（安全测试页）。需要你在三个点配合：
1. borrow_confirm 授权门：跑 `ucu answer --workdir <WORK> --id <id> --decision approve`
2. bsk 浏览器弹窗：点浏览器里的「确认借用」按钮
3. 接管/交还：`ucu handoff --workdir <WORK> --to human` / `--to agent`

脚本自动检测你的操作并继续，无需手动回车。
"""
import os
import sys
import threading
import time

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

from protocol import Action
from runtime import UnifiedRuntime

WORK = os.path.join(SCRIPTS, "..", ".ucu-borrow-live-test")
TARGET = "https://example.com/"


def main() -> None:
    os.makedirs(WORK, exist_ok=True)
    os.environ["UUC_BSK_WINDOW_MODE"] = "borrow"
    rt = UnifiedRuntime(work_dir=WORK, headless=False)
    rt.control.handoff("agent")
    print(f"workdir: {WORK}")

    try:
        # ---- 第 1 步：借用 example.com ----
        print("\n[1] 借用 example.com")
        print("    将弹出 borrow_confirm 请求，请执行：")
        print(f"    ucu answer --workdir {WORK} --id <id> --decision approve")
        print("    approve 后 bsk 还会弹浏览器确认框，请点「确认借用」。")
        result = rt.attach_bsk_page(TARGET, tab_id=None)
        print(f"    借用结果: mode={result.get('mode')} reason={result.get('reason')}")
        if result.get("mode") != "borrow":
            print("    借用未成功，测试结束。")
            return

        # ---- 第 2 步：快照拿引用 ----
        print("\n[2] 快照拿 @eN 引用")
        obs = rt.execute(Action(type="snapshot", meta={"driver": "bsk"}))
        refs = [r.id for r in obs.refs]
        print(f"    引用数: {len(refs)}，前 3: {refs[:3]}")
        if not refs:
            print("    没有引用，测试结束。")
            return

        # ---- 第 3 步：agent 操作时你接管 ----
        print("\n[3] 双向接手：agent 操作时你接管")
        print(f"    请执行接管：ucu handoff --workdir {WORK} --to human")
        box: dict = {}

        def worker():
            try:
                box["obs"] = rt.execute(
                    Action(type="click", target=refs[0], meta={"driver": "bsk",
                                                               "control_timeout": 90}))
            except Exception as e:  # noqa: BLE001
                box["exc"] = e

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        # 等用户接管（control.json 变 human），最多 90s
        seen_human = False
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if rt.control.state() == "human":
                seen_human = True
                break
            time.sleep(0.2)
        if not seen_human:
            print("    90s 内未检测到接管，跳过此步。")
        else:
            time.sleep(0.5)
            blocked = t.is_alive()
            print(f"    你已接管；agent 变更动作阻塞: {blocked}  "
                  f"{'✓ 正确' if blocked else '✗ 未阻塞（Bug1 未生效）'}")
            print(f"    请交还：ucu handoff --workdir {WORK} --to agent")
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and t.is_alive():
                time.sleep(0.2)
            t.join(10)
            if t.is_alive():
                print("    ✗ 交还后 agent 仍未恢复")
            else:
                exc = box.get("exc")
                if exc and "重新 snapshot" in str(exc):
                    print("    ✓ 正确：交还后旧引用失效，agent 被迫重新 snapshot")
                elif exc:
                    print(f"    交还后 agent 报错: {type(exc).__name__}: {exc}")
                else:
                    print("    agent 恢复并执行了动作（旧引用未失效）")

        # ---- 第 4 步：归还 ----
        print("\n[4] 归还借用标签")
        r = rt._bsk_driver().release_page()
        print(f"    归还结果: {r}")
    finally:
        rt.close()
        print("\n测试结束。")


if __name__ == "__main__":
    main()
