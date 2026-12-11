"""高难度压力测试：正确性优先，专打静默点错、挂死与泄漏。

设计文档：STRESS_HARD_DESIGN.md
用法：
    python stress_hard.py            # 全部阶段 P1-P7
    python stress_hard.py p1 p4     # 指定阶段
产物：results/stress-hard.json；exit 0 = 全部不变量成立，exit 1 = 有违反。
"""
from __future__ import annotations

import ctypes
import json
import random
import socket
import statistics
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from protocol import Action
from runtime import UnifiedRuntime

SEED = 1210
HANG_MS = 5000.0
random.seed(SEED)

WORK = HERE / ".stress-work"
RESULTS = HERE / "results" / "stress-hard.json"

rows: list[dict] = []
metrics: dict = {}


def check(phase: str, name: str, status: str, detail: str = "") -> None:
    rows.append({"phase": phase, "check": name, "status": status, "detail": detail})
    print(f"[{phase}] {name}: {status}" + (f" | {detail}" if detail else ""), flush=True)


def timed(rt: UnifiedRuntime, action: Action):
    t0 = time.perf_counter()
    try:
        obs = rt.execute(action)
        return obs, None, (time.perf_counter() - t0) * 1000
    except Exception as e:
        return None, f"{type(e).__name__}: {e}", (time.perf_counter() - t0) * 1000


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------- 夹具 ----------

CHURN = """<!doctype html><title>churn</title><div id=root></div><script>
var IDS = Array.from({length:12}, function(_,i){return i;}), tick = 0;
function build(){
  tick++; root.innerHTML = '';
  IDS.slice().sort(function(){return Math.random()-0.5;}).forEach(function(i){
    var b = document.createElement('button');
    b.textContent = LABEL(i, tick);
    b.onclick = function(){ window.last = this.textContent; };
    root.appendChild(b);
  });
}
build(); setInterval(build, 120);
</script>""".replace("LABEL(i, tick)", "LABEL")

BIG = ("<!doctype html><title>big</title>"
       + "".join(f"<input id='i{n}' value='v{n}'>" for n in range(50))
       + "".join(f"<button onclick=\"window.last='K{n}'\">K{n}</button>" for n in range(2000)))

RAPID = """<!doctype html><title>rapid</title>
<input id=f value=''><button id=go onclick="window.c=(window.c||0)+1;out.textContent=f.value">go</button>
<span id=out></span>"""

NAV = """<!doctype html><title>nav</title>
<button id=go onclick="location.replace('landed.html')">go</button>"""

LANDED = """<!doctype html><title>landed</title><p id=p>landed</p>"""

INNER = """<!doctype html><input id=inner value=iv><button id=ib onclick="window.parent.ifr=1">IB</button>"""

FRAMES = """<!doctype html><title>frames</title>
<iframe id=fr src="inner.html"></iframe>
<div id=host></div><script>
host.attachShadow({mode:'open'}).innerHTML = '<button id=sd onclick="window.sd=1">SD</button>';
</script>"""

CANVAS = """<!doctype html><title>canvas</title>
<canvas id=c width=1200 height=800 style="width:100vw;height:100vh"></canvas>
<script>var x=c.getContext('2d');x.fillStyle='#336';x.fillRect(0,0,1200,800);
x.fillStyle='#fff';x.fillRect(100,100,200,150);</script>"""


def write_fixtures() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "churnA.html").write_text(CHURN.replace("LABEL", "'B'+i"), encoding="utf-8")
    (WORK / "churnB.html").write_text(CHURN.replace("LABEL", "'B'+i+'-'+tick"), encoding="utf-8")
    (WORK / "big.html").write_text(BIG, encoding="utf-8")
    (WORK / "rapid.html").write_text(RAPID, encoding="utf-8")
    (WORK / "nav.html").write_text(NAV, encoding="utf-8")
    (WORK / "landed.html").write_text(LANDED, encoding="utf-8")
    (WORK / "inner.html").write_text(INNER, encoding="utf-8")
    (WORK / "frames.html").write_text(FRAMES, encoding="utf-8")
    (WORK / "canvas.html").write_text(CANVAS, encoding="utf-8")


# ---------- P1 DOM 搅动竞态 ----------

def p1(rt: UnifiedRuntime, base: str) -> None:
    for variant, page in (("A", "churnA.html"), ("B", "churnB.html")):
        wrong = clean_err = correct = slow = snap_err = 0
        lat = []
        for i in range(20):
            rt.execute(Action(type="navigate", target=f"{base}/{page}"))
            obs, err, _ = timed(rt, Action(type="snapshot"))
            if err or not obs or not obs.refs:
                snap_err += 1
                continue
            ref = random.choice(obs.refs[:8])
            expected = ref.name
            rt.execute(Action(type="evaluate", value="window.last=undefined"))
            time.sleep(random.uniform(0, 0.4))
            _, cerr, el = timed(rt, Action(type="click", target=ref.id))
            lat.append(el)
            if el > HANG_MS:
                slow += 1
                check(f"p1{variant}", f"iter{i} 挂死嫌疑", "VIOLATION", f"{el:.0f}ms")
                continue
            if cerr:
                clean_err += 1
                continue
            obs2, _, _ = timed(rt, Action(type="evaluate", value="window.last"))
            got = (obs2.text if obs2 else "").strip()
            if got == expected:
                correct += 1
            else:
                wrong += 1
                check(f"p1{variant}", f"iter{i} 静默点错", "VIOLATION",
                      f"快照={expected!r} 实际点击={got!r}")
        m = {"correct": correct, "clean_error": clean_err, "wrong_click": wrong,
             "hang": slow, "snapshot_error": snap_err,
             "click_ms_median": round(statistics.median(lat), 1) if lat else None}
        metrics[f"p1{variant}"] = m
        status = "VIOLATION" if (wrong or slow) else "PASS"
        check(f"p1{variant}", "竞态不变量", status, json.dumps(m, ensure_ascii=False))


# ---------- P2 大规模 DOM ----------

def p2(rt: UnifiedRuntime, base: str) -> None:
    rt.execute(Action(type="navigate", target=f"{base}/big.html"))
    lat = []
    count = None
    for _ in range(10):
        obs, err, el = timed(rt, Action(type="snapshot"))
        if err:
            check("p2", "snapshot 报错", "VIOLATION", err)
            return
        lat.append(el)
        count = obs.meta.get("count", len(obs.refs))
    med = statistics.median(lat)
    p95 = sorted(lat)[int(len(lat) * 0.95) - 1]
    metrics["p2"] = {"count": count, "median_ms": round(med, 1), "p95_ms": round(p95, 1)}
    check("p2", "引用上限 ≤40", "PASS" if count <= 40 else "VIOLATION", f"count={count}")
    check("p2", f"2050 元素快照延迟", "SLOW" if med > 500 else "PASS",
          f"median={med:.1f}ms p95={p95:.1f}ms")
    if count and count >= 40:
        last_ref = f"@e{count}"
        rt.execute(Action(type="fill", target=last_ref, value="vv"))
        obs, err, _ = timed(rt, Action(type="read", target=last_ref))
        got = (obs.text if obs else "").strip()
        check("p2", "末位引用动作正确", "PASS" if got == "vv" and not err else "VIOLATION",
              f"fill@{last_ref} 读回={got!r} err={err}")


# ---------- P3 高频连续动作 ----------

def p3(rt: UnifiedRuntime, base: str) -> None:
    rt.execute(Action(type="navigate", target=f"{base}/rapid.html"))
    rt.execute(Action(type="snapshot"))
    fails = 0
    t0 = time.perf_counter()
    for i in range(150):
        val = f"x{i}"
        _, err, _ = timed(rt, Action(type="fill", target="#f", value=val))
        if err:
            fails += 1
            continue
        if i % 20 == 0:
            obs, _, _ = timed(rt, Action(type="read", target="#f"))
            if not obs or obs.text.strip() != val:
                fails += 1
                check("p3", f"iter{i} 回读不一致", "VIOLATION", f"{obs.text if obs else None!r} != {val!r}")
            _, _, _ = timed(rt, Action(type="click", target="#go"))
            obs, _, _ = timed(rt, Action(type="evaluate", value="String(window.c)"))
            if not obs or obs.text.strip() != str(i // 20 + 1):
                fails += 1
                check("p3", f"iter{i} 计数不一致", "VIOLATION", f"c={obs.text if obs else None}")
        else:
            _, err, _ = timed(rt, Action(type="press", value="a"))
            if err:
                fails += 1
    wall = time.perf_counter() - t0
    metrics["p3"] = {"actions": 150, "fails": fails, "wall_s": round(wall, 1),
                     "actions_per_s": round(150 / wall, 1)}
    check("p3", "150 次连续动作", "VIOLATION" if fails else "PASS",
          f"失败 {fails} 次, 总耗时 {wall:.1f}s, {150 / wall:.1f} 动作/秒")


# ---------- P4 句柄与内存 ----------

class _PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


def rss_mb() -> float:
    pmc = _PMC()
    pmc.cb = ctypes.sizeof(_PMC)
    fn = ctypes.windll.psapi.GetProcessMemoryInfo
    fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        raise OSError(f"GetProcessMemoryInfo failed: {ctypes.GetLastError()}")
    return pmc.WorkingSetSize / 1048576


def handles() -> int:
    h = wintypes.DWORD()
    fn = ctypes.windll.kernel32.GetProcessHandleCount
    fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(h)):
        raise OSError(f"GetProcessHandleCount failed: {ctypes.GetLastError()}")
    return h.value


def p4(rt: UnifiedRuntime, base: str) -> None:
    rt.execute(Action(type="navigate", target=f"{base}/rapid.html"))
    for _ in range(30):
        rt.execute(Action(type="snapshot"))
    base_rss, base_h = rss_mb(), handles()
    shot = WORK / "p4.png"
    samples = []
    for i in range(250):
        rt.execute(Action(type="snapshot"))
        if i < 100:
            rt.execute(Action(type="screenshot", artifact=str(shot)))
        if i % 50 == 0:
            samples.append({"i": i, "rss_mb": round(rss_mb(), 1), "handles": handles()})
    fin_rss, fin_h = rss_mb(), handles()
    drss, dh = fin_rss - base_rss, fin_h - base_h
    metrics["p4"] = {"base_rss_mb": round(base_rss, 1), "final_rss_mb": round(fin_rss, 1),
                     "rss_delta_mb": round(drss, 1), "handle_delta": dh, "samples": samples}
    check("p4", "RSS 增量 <80MB", "VIOLATION" if drss >= 80 else "PASS",
          f"{base_rss:.1f} -> {fin_rss:.1f} MB (+{drss:.1f})")
    check("p4", "句柄增量 <100", "VIOLATION" if dh >= 100 else "PASS",
          f"{base_h} -> {fin_h} (+{dh})")


# ---------- P5 导航打断竞态 ----------

def p5(rt: UnifiedRuntime, base: str) -> None:
    outcomes = {"clean_error": 0, "landed": 0, "hang": 0, "weird": 0}
    for i in range(8):
        rt.execute(Action(type="navigate", target=f"{base}/nav.html"))
        rt.execute(Action(type="snapshot"))
        _, cerr, el1 = timed(rt, Action(type="click", target="@e1"))
        obs, err, el2 = timed(rt, Action(type="evaluate", value="document.title"))
        el = el1 + el2
        if el > HANG_MS:
            outcomes["hang"] += 1
            check("p5", f"iter{i} 挂死嫌疑", "VIOLATION", f"{el:.0f}ms")
            continue
        if cerr or err:
            outcomes["clean_error"] += 1
        elif obs and obs.text.strip() == "landed":
            outcomes["landed"] += 1
        else:
            outcomes["weird"] += 1
            check("p5", f"iter{i} 异常结果", "VIOLATION",
                  f"click_err={cerr} eval_err={err} title={obs.text if obs else None!r}")
    metrics["p5"] = outcomes
    check("p5", "导航竞态不变量", "VIOLATION" if (outcomes["hang"] or outcomes["weird"]) else "PASS",
          json.dumps(outcomes, ensure_ascii=False))


# ---------- P6 iframe 与 Shadow DOM ----------

def p6(rt: UnifiedRuntime, base: str) -> None:
    rt.execute(Action(type="navigate", target=f"{base}/frames.html"))
    obs, err, el = timed(rt, Action(type="snapshot"))
    if err or not obs:
        check("p6", "snapshot", "VIOLATION", err or "no observation")
        return
    refs = [(r.id, r.kind, r.name) for r in obs.refs]
    metrics["p6"] = {"refs": refs, "snapshot_ms": round(el, 1)}
    clicked = {"ifr": None, "sd": None}
    for r in obs.refs[:6]:
        rid, kind, name = r.id, r.kind, r.name
        _, cerr, cel = timed(rt, Action(type="click", target=rid))
        if cel > HANG_MS:
            check("p6", f"{rid} 挂死嫌疑", "VIOLATION", f"{cel:.0f}ms")
        obs2, _, _ = timed(rt, Action(type="evaluate", value="String([window.ifr||0, window.sd||0])"))
        got = (obs2.text if obs2 else "").strip()
        if got not in ("[0, 0]", "[0,0]"):
            clicked["ifr"] = "1" if "1, 0" in got or "1,0" in got else clicked["ifr"]
            clicked["sd"] = "1" if "1]" in got else clicked["sd"]
    check("p6", "嵌套元素可达性", "GAP" if not (clicked["ifr"] or clicked["sd"]) else "PASS",
          f"refs={refs} 落点={clicked}")


# ---------- P7 canvas 兜底 ----------

def p7(rt: UnifiedRuntime, base: str) -> None:
    rt.execute(Action(type="navigate", target=f"{base}/canvas.html"))
    obs, err, el = timed(rt, Action(type="observe"))
    if err or not obs:
        check("p7", "observe", "VIOLATION", err or "no observation")
        return
    meta = obs.meta
    metrics["p7"] = {"source": meta.get("observation_source"), "needs_vision": meta.get("needs_vision"),
                     "reason": meta.get("decision_reason"), "ms": round(el, 1)}
    ok = (meta.get("observation_source") == "vision" and meta.get("needs_vision") is True
          and bool(obs.artifact))
    check("p7", "canvas 视觉兜底", "PASS" if ok else "VIOLATION",
          f"source={meta.get('observation_source')} needs_vision={meta.get('needs_vision')} "
          f"reason={meta.get('decision_reason')} artifact={obs.artifact}")


PHASES = {"p1": p1, "p2": p2, "p3": p3, "p4": p4, "p5": p5, "p6": p6, "p7": p7}


def main() -> int:
    write_fixtures()
    (HERE / "results").mkdir(exist_ok=True)
    port = free_port()
    srv = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
        cwd=WORK, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.8)
    base = f"http://127.0.0.1:{port}"
    rt = UnifiedRuntime(work_dir=str(WORK / "rt"), headless=True)
    wanted = sys.argv[1:] or list(PHASES)
    try:
        for key in wanted:
            fn = PHASES.get(key)
            if fn is None:
                check(key, "未知阶段", "VIOLATION", f"{key} 不在 {list(PHASES)}")
                continue
            try:
                fn(rt, base)
            except Exception as e:
                check(key, "阶段崩溃", "VIOLATION", f"{type(e).__name__}: {e}")
    finally:
        try:
            rt.close()
        except Exception:
            pass
        srv.terminate()
    violations = [r for r in rows if r["status"] == "VIOLATION"]
    summary = {"seed": SEED, "phases": wanted, "total_checks": len(rows),
               "violations": len(violations),
               "gaps": len([r for r in rows if r["status"] == "GAP"]),
               "slow": len([r for r in rows if r["status"] == "SLOW"])}
    RESULTS.write_text(json.dumps({"summary": summary, "metrics": metrics, "rows": rows},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n== 汇总 ==", json.dumps(summary, ensure_ascii=False))
    print(f"产物: {RESULTS}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
