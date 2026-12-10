"""清理失败注入：桌面异常必须关自有窗口，强杀路径必须最终 wait。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import run_benchmark as bench
from drivers.desktop import DesktopDriver
import uiautomation as auto


class TimeoutThenExitProcess:
    def __init__(self):
        self.terminated = False
        self.killed = False
        self.wait_calls = []

    def terminate(self):
        self.terminated = True

    def wait(self, timeout):
        self.wait_calls.append(timeout)
        if len(self.wait_calls) == 1:
            raise subprocess.TimeoutExpired("fake-owned-process", timeout)
        return 0

    def kill(self):
        self.killed = True


def test_forced_kill_wait():
    fake = TimeoutThenExitProcess()
    bench.stop_process(fake)
    assert fake.terminated and fake.killed and fake.wait_calls == [10, 5], vars(fake)
    return "terminate→timeout→kill→wait(5) 已执行"


def test_desktop_exception_cleanup():
    original = DesktopDriver.execute
    seen = {"driver": None, "window_name": None}

    def injected(self, action):
        seen["driver"] = self
        if action.type == "navigate":
            seen["window_name"] = action.meta["window_name"]
            return original(self, action)
        if action.type == "fill":
            raise AssertionError("injected desktop failure after binding task-owned document")
        return original(self, action)

    bench.N_DESKTOP_START = 1
    bench.N_WARM = 1
    bench.WORK.mkdir(parents=True, exist_ok=True)
    DesktopDriver.execute = injected
    caught = None
    try:
        bench.desktop_benchmark()
    except AssertionError as exc:
        caught = str(exc)
    finally:
        DesktopDriver.execute = original
        # 若修复无效，此补充清理只针对测试记录的精确绑定窗口；不按进程名全局杀。
        if seen["driver"] is not None:
            seen["driver"].close()

    assert caught and "injected desktop failure" in caught, caught
    remaining = [c.Name for c in auto.GetRootControl().GetChildren()
                 if c.ClassName == "Notepad" and c.Name == seen["window_name"]]
    assert not remaining, f"异常后仍遗留任务窗口: {remaining}"
    return f"异常传播且已关闭唯一测试窗口: {seen['window_name']}"


def main():
    results = {
        "forced_kill_wait": test_forced_kill_wait(),
        "desktop_exception_cleanup": test_desktop_exception_cleanup(),
    }
    out = bench.OUT / "cleanup-validation.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
