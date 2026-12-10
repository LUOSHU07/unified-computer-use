"""BrowserSkill 后端实时延迟基准：本地表单页，经 BskDriver 驱动真实登录浏览器。"""
import json
import os
import socket
import statistics
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

from drivers.bsk import BskDriver
from protocol import Action

WORK = os.path.join(HERE, ".work-bsk")
os.makedirs(WORK, exist_ok=True)

INDEX = """<!doctype html><title>bench</title>
<input id='name' aria-label='Name'>
<button id='go' onclick="window.c=(window.c||0)+1">Go</button>
<button id='b1'>B1</button>
<button id='b2'>B2</button>
"""
with open(os.path.join(WORK, "index.html"), "w", encoding="utf-8") as f:
    f.write(INDEX)

PORT = 8777


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
URL = f"http://127.0.0.1:{PORT}/"


def measure(fn, n):
    samples = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000)
    return samples


def report(name, samples):
    s = sorted(samples)
    med = statistics.median(s)
    p95 = s[int(len(s) * 0.95) - 1] if len(s) > 1 else s[0]
    print(f"{name:14s} n={len(s):2d}  median={med:7.1f} ms  p95={p95:7.1f} ms  min={s[0]:6.1f} ms")
    return med


srv = subprocess.Popen([sys.executable, "-m", "http.server", str(PORT), "--bind", "127.0.0.1"],
                       cwd=WORK, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    time.sleep(1.0)
    drv = BskDriver(tmp_dir=WORK)
    # 基准跑完必须真正结束会话：BskDriver.close() 在常驻模式（默认）下只丢上下文、
    # 保留会话与 Agent 窗口，会留下 wnkx 这类残留会话（交接单附带观察 1）。
    drv._keep_session = False
    try:
        t0 = time.perf_counter()
        nav = drv.execute(Action(type="navigate", target=URL))
        open_ms = (time.perf_counter() - t0) * 1000
        print(f"open(会话建立+navigate) = {open_ms:.0f} ms")
        print("refs:", [(r.id, r.kind, r.name) for r in nav.refs])
        assert nav.refs, "open 后无 refs"

        report("snapshot", measure(lambda: drv.execute(Action(type="snapshot")), 15))
        report("fill @e1", measure(lambda: drv.execute(Action(type="fill", target="@e1", value="x")), 15))
        report("click @e2", measure(lambda: drv.execute(Action(type="click", target="@e2")), 15))
        report("read @e1", measure(lambda: drv.execute(Action(type="read", target="@e1")), 15))
        report("observe", measure(lambda: drv.execute(Action(type="observe")), 10))
        report("screenshot", measure(lambda: drv.execute(Action(type="screenshot", artifact=os.path.join(WORK, "s.png"))), 5))

        # 校验点击真的生效
        ev = drv.execute(Action(type="evaluate", value="window.c"))
        print("window.c (点击计数) =", ev.text[:200])
    finally:
        drv.close()
finally:
    srv.terminate()
