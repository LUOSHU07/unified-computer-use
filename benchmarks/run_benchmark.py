"""当前 unified-computer-use 可复现性能基准。

同条件有头新启动/CDP、直接进程/daemon、CLI、独立任务文档桌面 UIA。
只关闭本脚本启动的浏览器和精确绑定窗口。exit=0 表示样本与正确性断言完成，
不表示达到任何预设速度或优于其他产品。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
import urllib.request
import uuid
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
SCRIPTS = PROJECT / "scripts"
OUT = ROOT / "results"
WORK = ROOT / ".work"
sys.path.insert(0, str(SCRIPTS))

from daemon import call
from drivers.browser import BrowserDriver, find_browser
from drivers.desktop import DesktopDriver
from protocol import Action
from runtime import UnifiedRuntime

N_START = 9
N_WARM = 30
N_LARGE_ACTION = 9
N_DESKTOP_START = 3
# 旧版本数据只用于报告参照；新样本均来自本次相同有头静态夹具。
OLD_REFERENCE_MS = {
    "direct_snapshot": 3.7,
    "direct_evaluate": 2.1,
    "direct_fill": 10.1,
    "direct_click": 46.8,
    "direct_screenshot": 42.7,
    "desktop_fill": 518.6,
    "desktop_read": 12.7,
}

SAMPLES: dict[str, list[float]] = defaultdict(list)
CHECKS: Counter[str] = Counter()
META_ROWS: list[dict[str, Any]] = []


def quote_fixture(variant: str = "") -> str:
    from urllib.parse import quote
    # 48 个可见按钮让 snapshot 达到 40 条上限，另有隐藏控件用于跳过/释放路径。
    buttons = "".join(
        f"<button id='b{i}' onclick='window.clicks=(window.clicks||0)+1'>Button {i}</button>"
        for i in range(48)
    )
    hidden = "".join(f"<input type='hidden' id='hidden{i}'>" for i in range(8))
    html = (
        "<!doctype html><title>ucu-perf-fixture</title>"
        "<input id='value' aria-label='Bench value'>"
        f"{hidden}{buttons}<p>{variant}</p>"
    )
    return "data:text/html," + quote(html)


FIXTURE_URL = quote_fixture()
PAGE_SHA256 = hashlib.sha256(FIXTURE_URL.encode("utf-8")).hexdigest()


def text_of(response: Any) -> str:
    if isinstance(response, dict):
        return response.get("observation", {}).get("text", "")
    return response.text


def measure(label: str, fn: Callable[[], Any], validator: Callable[[Any], None]) -> Any:
    start = time.perf_counter_ns()
    response = fn()
    elapsed_ms = (time.perf_counter_ns() - start) / 1_000_000
    validator(response)
    SAMPLES[label].append(elapsed_ms)
    CHECKS[label] += 1
    return response


def require_text(expected: str) -> Callable[[Any], None]:
    def validator(response: Any) -> None:
        assert text_of(response) == expected, (text_of(response), expected)
    return validator


def free_port() -> int:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_cdp(port: int, process: subprocess.Popen, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1):
                return
        except Exception:
            if process.poll() is not None:
                raise RuntimeError(f"CDP 测试浏览器退出，exit={process.returncode}")
            time.sleep(0.1)
    raise TimeoutError("CDP 测试浏览器未就绪")


def wait_tcp(port: int, process: subprocess.Popen, timeout: float = 40) -> None:
    import socket
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            if process.poll() is not None:
                raise RuntimeError(f"daemon 退出，exit={process.returncode}")
            time.sleep(0.1)
    raise TimeoutError("daemon 未就绪")


def stop_process(process: subprocess.Popen) -> None:
    """终止本基准创建的进程，并确认最终退出。"""
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def startup_benchmark(cdp_port: int) -> None:
    print("STEP startup: headed local launch vs headed CDP", flush=True)
    for index in range(N_START):
        modes = ["local_launch", "cdp_connect"]
        if index % 2:
            modes.reverse()  # 交错顺序，降低系统漂移对单侧样本的系统性影响
        for mode in modes:
            cdp_url = f"http://127.0.0.1:{cdp_port}" if mode == "cdp_connect" else None
            work = WORK / f"startup-{mode}-{index}"
            work.mkdir(parents=True, exist_ok=True)
            started = time.perf_counter_ns()
            driver = BrowserDriver(str(work), headless=False, cdp_url=cdp_url)
            init_ms = (time.perf_counter_ns() - started) / 1_000_000
            try:
                first_nav_started = time.perf_counter_ns()
                obs = driver.execute(Action(type="navigate", target=FIXTURE_URL))
                first_nav_ms = (time.perf_counter_ns() - first_nav_started) / 1_000_000
                assert obs.text == "ucu-perf-fixture"
                total_ms = (time.perf_counter_ns() - started) / 1_000_000
                for phase, value in (("init", init_ms), ("first_navigate", first_nav_ms), ("total", total_ms)):
                    SAMPLES[f"{mode}_{phase}"].append(value)
                    CHECKS[f"{mode}_{phase}"] += 1
            finally:
                driver.close()


def make_direct_actions(rt: UnifiedRuntime) -> Callable[[dict[str, Any]], Any]:
    return lambda action: rt.execute(Action(**action))


def make_daemon_actions(port: int) -> Callable[[dict[str, Any]], Any]:
    return lambda action: call(port, action)


def warm_browser_actions(prefix: str, execute: Callable[[dict[str, Any]], Any]) -> None:
    print(f"STEP warm: {prefix}", flush=True)
    measure(f"{prefix}_navigate", lambda: execute({"type": "navigate", "target": FIXTURE_URL}),
            require_text("ucu-perf-fixture"))
    for index in range(N_WARM):
        obs = measure(f"{prefix}_snapshot", lambda: execute({"type": "snapshot"}), snap_validator)
        measure(f"{prefix}_fill", lambda: execute({"type": "fill", "target": "@e1", "value": f"bench-{index}"}),
                require_text("filled @e1"))
        measure(f"{prefix}_read", lambda: execute({"type": "read", "target": "@e1"}),
                require_text(f"bench-{index}"))
        measure(f"{prefix}_press", lambda: execute({"type": "press", "value": "Control+A"}),
                require_text("pressed Control+A"))
        # Backspace 的执行与空白回读不计入 press 计时，但作为每次按键组合的事实校验。
        assert text_of(execute({"type": "press", "value": "Backspace"})) == "pressed Backspace"
        assert text_of(execute({"type": "read", "target": "@e1"})) == ""
        measure(f"{prefix}_click", lambda: execute({"type": "click", "target": "@e2"}),
                require_text("clicked @e2"))
        measure(f"{prefix}_evaluate", lambda: execute({"type": "evaluate", "value": "window.clicks"}),
                require_text(str(index + 1)))

    for index in range(N_LARGE_ACTION):
        image = OUT / f"{prefix}-screenshot-{index}.png"
        def valid_screenshot(response: Any) -> None:
            path = response.artifact if hasattr(response, "artifact") else response["observation"]["artifact"]
            assert Path(path).stat().st_size > 500, path
        measure(f"{prefix}_screenshot", lambda: execute({"type": "screenshot", "artifact": str(image)}), valid_screenshot)
        page = quote_fixture(f"nav-sample-{index}")
        measure(f"{prefix}_navigate", lambda: execute({"type": "navigate", "target": page}),
                require_text("ucu-perf-fixture"))


def snap_validator(response: Any) -> None:
    if isinstance(response, dict):
        observation = response["observation"]
        refs = observation["refs"]
    else:
        refs = response.refs
    assert len(refs) == 40, len(refs)


def browser_direct_benchmark(cdp_port: int) -> None:
    rt = UnifiedRuntime(str(WORK / "direct-runtime"), headless=False,
                        cdp_url=f"http://127.0.0.1:{cdp_port}")
    try:
        warm_browser_actions("direct", make_direct_actions(rt))
    finally:
        rt.close()


def daemon_benchmark() -> None:
    port = free_port()
    stdout_path = OUT / "daemon-stdout.log"
    stderr_path = OUT / "daemon-stderr.log"
    with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
        process = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "ucu.py"), "serve", "--headed",
             "--port", str(port), "--workdir", str(WORK / "daemon-runtime")],
            stdout=out, stderr=err,
        )
    try:
        wait_tcp(port, process)
        warm_browser_actions("daemon", make_daemon_actions(port))
        # 用户常用 CLI：单动作包含新 Python 解释器和 TCP 客户端进程成本。
        for _ in range(N_LARGE_ACTION):
            def cli_evaluate() -> dict[str, Any]:
                result = subprocess.run(
                    [sys.executable, str(SCRIPTS / "ucu.py"), "call", "--port", str(port),
                     "--json", '{"type":"evaluate","value":"1+1"}'],
                    capture_output=True, timeout=30,
                )
                decoded = (result.stdout or b"").decode("utf-8", "replace")
                if result.returncode != 0:
                    raise RuntimeError(decoded + (result.stderr or b"").decode("utf-8", "replace"))
                return json.loads(decoded)
            measure("daemon_cli_evaluate", cli_evaluate, require_text("2"))
    finally:
        stop_process(process)


def desktop_benchmark() -> None:
    print("STEP desktop: UIA task-owned document", flush=True)
    driver = DesktopDriver()
    for index in range(N_DESKTOP_START):
        name = f"ucu-perf-{uuid.uuid4().hex}.txt"
        path = WORK / "desktop" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        meta = {"driver": "desktop", "class_name": "Notepad", "allow_reuse": True,
                "args": [str(path)], "window_name": f"{name} - Notepad"}
        try:
            measure("desktop_launch", lambda: driver.execute(Action(type="navigate", target=str(NOTEPAD), meta=meta)),
                    require_text(f"{name} - Notepad"))
            if index == N_DESKTOP_START - 1:
                for action_index in range(N_WARM):
                    expected = f"desktop-{action_index}"
                    measure("desktop_fill", lambda: driver.execute(Action(type="fill", value=expected)),
                            require_text(f"typed {expected}"))
                    measure("desktop_read", lambda: driver.execute(Action(type="read")), require_text(expected))
                    measure("desktop_snapshot", lambda: driver.execute(Action(type="snapshot")), snap_exists)
        finally:
            # 即使断言/驱动调用失败也关闭精确绑定窗口，不批量结束用户进程。
            driver.close()


def snap_exists(response: Any) -> None:
    refs = response["observation"]["refs"] if isinstance(response, dict) else response.refs
    assert refs, "desktop snapshot 不应为空"


def percentile95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def summary_row(label: str, values: list[float]) -> dict[str, Any]:
    old = OLD_REFERENCE_MS.get(label)
    median = statistics.median(values)
    return {
        "metric": label,
        "n": len(values),
        "median_ms": round(median, 3),
        "p95_ms": round(percentile95(values), 3),
        "mean_ms": round(statistics.mean(values), 3),
        "stdev_ms": round(statistics.stdev(values), 3) if len(values) > 1 else 0.0,
        "min_ms": round(min(values), 3),
        "max_ms": round(max(values), 3),
        "old_reference_median_ms": old,
        "median_over_old_reference": round(median / old, 3) if old else None,
    }


def save_plot(rows: list[dict[str, Any]]) -> None:
    import matplotlib.pyplot as plt
    import numpy as np
    lookup = {r["metric"]: r for r in rows}
    fig, axes = plt.subplots(1, 3, figsize=(17, 7))

    startup = ["local_launch_init", "cdp_connect_init", "local_launch_total", "cdp_connect_total"]
    x = np.arange(len(startup))
    axes[0].bar(x - 0.18, [lookup[m]["median_ms"] for m in startup], width=0.36, label="Median")
    axes[0].bar(x + 0.18, [lookup[m]["p95_ms"] for m in startup], width=0.36, label="P95")
    axes[0].set_xticks(x, [m.replace("_", "\n") for m in startup], fontsize=8)
    axes[0].set_title("Headed startup / CDP (ms)")

    actions = ["evaluate", "snapshot", "fill", "read", "click", "press", "navigate", "screenshot"]
    x = np.arange(len(actions))
    for offset, prefix in ((-0.2, "direct"), (0.2, "daemon")):
        axes[1].bar(x + offset, [lookup[f"{prefix}_{m}"]["median_ms"] for m in actions],
                    width=0.38, label=f"{prefix} median")
    axes[1].set_yscale("log")
    axes[1].set_xticks(x, actions, rotation=35, ha="right")
    axes[1].set_title("Browser actions on one headed fixture (ms, log)")

    desktop = ["desktop_launch", "desktop_fill", "desktop_read", "desktop_snapshot", "daemon_cli_evaluate"]
    x = np.arange(len(desktop))
    axes[2].bar(x - 0.18, [lookup[m]["median_ms"] for m in desktop], width=0.36, label="Median")
    axes[2].bar(x + 0.18, [lookup[m]["p95_ms"] for m in desktop], width=0.36, label="P95")
    axes[2].set_yscale("log")
    axes[2].set_xticks(x, [m.replace("_", "\n") for m in desktop], fontsize=8, rotation=15)
    axes[2].set_title("Desktop UIA and daemon CLI (ms, log)")

    for ax in axes:
        ax.grid(axis="y", alpha=0.25)
        ax.set_ylabel("Latency (ms)")
        ax.legend(fontsize=8)
    fig.suptitle("Current unified-computer-use measured performance")
    fig.tight_layout()
    fig.savefig(OUT / "performance-summary.png", dpi=170)
    plt.close(fig)


def validate_samples() -> None:
    expected = N_WARM
    for prefix in ("direct", "daemon"):
        for action in ("snapshot", "fill", "read", "click", "press", "evaluate"):
            assert CHECKS[f"{prefix}_{action}"] == expected, f"{prefix}_{action}"
        assert CHECKS[f"{prefix}_navigate"] == N_LARGE_ACTION + 1
        assert len(SAMPLES[f"{prefix}_navigate"]) == N_LARGE_ACTION + 1
        assert CHECKS[f"{prefix}_screenshot"] == N_LARGE_ACTION
    for mode in ("local_launch", "cdp_connect"):
        for phase in ("init", "first_navigate", "total"):
            assert len(SAMPLES[f"{mode}_{phase}"]) == N_START
    for action in ("desktop_fill", "desktop_read", "desktop_snapshot"):
        assert len(SAMPLES[action]) == N_WARM
    assert len(SAMPLES["desktop_launch"]) == N_DESKTOP_START
    assert len(SAMPLES["daemon_cli_evaluate"]) == N_LARGE_ACTION


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    cdp_port = free_port()
    profile = WORK / f"cdp-profile-{uuid.uuid4().hex}"
    profile.mkdir(parents=True, exist_ok=True)
    cdp_process = subprocess.Popen([
        find_browser(), f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "about:blank",
    ])
    try:
        wait_cdp(cdp_port, cdp_process)
        startup_benchmark(cdp_port)
        browser_direct_benchmark(cdp_port)
        daemon_benchmark()
        desktop_benchmark()
        validate_samples()
    except Exception as exc:
        error = {"timestamp": datetime.now().astimezone().isoformat(), "error": repr(exc),
                 "partial_samples": {k: [round(v, 3) for v in values] for k, values in SAMPLES.items()}}
        (OUT / "benchmark-error.json").write_text(json.dumps(error, ensure_ascii=False, indent=2), encoding="utf-8")
        raise
    finally:
        stop_process(cdp_process)

    rows = [summary_row(label, values) for label, values in SAMPLES.items()]
    environment = {
        "timestamp": datetime.now().astimezone().isoformat(),
        "platform": platform.platform(),
        "python": sys.version,
        "browser": find_browser(),
        "fixture": {"sha256": PAGE_SHA256, "visible_selector_limit": 40, "buttons": 48,
                    "hidden_inputs": 8, "mode": "headed", "network": "data URL / loopback daemon only"},
        "counts": {"startup": N_START, "warm": N_WARM, "large_action": N_LARGE_ACTION,
                   "desktop_launch": N_DESKTOP_START},
        "old_reference": {"path": str(PROJECT.parent / "unified-agent-runtime" / "BENCH.md"),
                          "note": "旧版本/旧语境参照，不用于宣称同场跨版本比例是严格回归测试"},
        "code_sha256": {rel: hashlib.sha256((SCRIPTS / rel).read_bytes()).hexdigest()
                        for rel in ("drivers/browser.py", "drivers/desktop.py", "daemon.py", "runtime.py", "ucu.py")},
        "samples_ms": {k: [round(v, 6) for v in values] for k, values in SAMPLES.items()},
        "checks": dict(CHECKS),
    }
    result = {"environment": environment, "summary": rows}
    (OUT / "raw-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT / "metrics-summary.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    save_plot(rows)
    print("PASS: all sample-count and correctness checks", flush=True)
    for row in rows:
        print(f"{row['metric']}: n={row['n']} median={row['median_ms']} p95={row['p95_ms']} ms", flush=True)


NOTEPAD = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "notepad.exe"

if __name__ == "__main__":
    main()
