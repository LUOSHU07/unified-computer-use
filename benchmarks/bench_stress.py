"""高强度性能基准（分阶段执行，避免单次调用过长）。

阶段：
  spawn        bsk CLI 进程启动 + IPC 底价
  bsk-small    bsk 后端，40 元素夹具
  bsk-real     bsk 后端，约 200 元素真实页
  pw-small     内置 Playwright 后端，同夹具
  pw-real      内置 Playwright 后端，同真实页
  sync         bsk cooperate sync 的"未变化"快路径
  mcp          探针：bsk mcp 常驻进程能否消除每动作进程开销

用法：
  python bench_stress.py --stage bsk-small --n 50
  python bench_stress.py --report
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

RESULTS = os.path.join(HERE, "results")
os.makedirs(RESULTS, exist_ok=True)
BSK = os.environ.get("UUC_BSK_PATH") or r"D:\Agent\bsk\bsk.exe"

# ---- 夹具 ----
SMALL = """<!doctype html><html><head><meta charset="utf-8"><title>small-fixture</title></head><body>
<input id="q" aria-label="Query">
""" + "".join(f'<button id="b{i}">Action {i}</button>' for i in range(48)) + """
""" + "".join(f'<input id="h{i}" style="display:none" aria-label="hidden{i}">' for i in range(8)) + """
</body></html>"""

REAL = """<!doctype html><html><head><meta charset="utf-8"><title>realistic-fixture</title></head><body>
<header><nav aria-label="主导航">
""" + "".join(f'<a href="#nav{i}">Section {i}</a>' for i in range(10)) + """
</nav></header>
<main>
<form id="f" aria-label="订单表单">
""" + "".join(
    f'<label>Field {i}<input id="f{i}" aria-label="Field {i}" value="v{i}"></label>'
    for i in range(8)) + """
<select id="s1" aria-label="Country"><option>CN</option><option>US</option></select>
<select id="s2" aria-label="Currency"><option>CNY</option><option>USD</option></select>
<select id="s3" aria-label="Channel"><option>Web</option><option>Store</option></select>
""" + "".join(
    f'<label><input type="checkbox" id="c{i}" aria-label="Option {i}"> Option {i}</label>'
    for i in range(6)) + """
<button id="submit" type="button">提交订单</button>
<button id="cancel" type="button">取消</button>
</form>
<table aria-label="明细">
<thead><tr><th>#</th><th>名称</th><th>数量</th><th>操作</th></tr></thead>
<tbody>
""" + "".join(
    f'<tr><td>{i}</td><td>Item {i}</td><td>{i * 3}</td>'
    f'<td><a href="#row{i}">查看 {i}</a> <button id="e{i}">编辑</button></td></tr>'
    for i in range(20)) + """
</tbody></table>
</main>
<footer>""" + "".join(f'<button id="ft{i}">Footer {i}</button>' for i in range(6)) + """</footer>
</body></html>"""

PAGES = {"/small": SMALL, "/real": REAL}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0])
        if body is None:
            self.send_error(404)
            return
        raw = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def serve():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"


# ---- 统计 ----
def stats(samples_ms: list[float]) -> dict:
    s = sorted(samples_ms)
    n = len(s)
    mean = statistics.fmean(s)
    sd = statistics.stdev(s) if n > 1 else 0.0
    def pct(p):
        if n == 1:
            return s[0]
        idx = min(n - 1, max(0, int(round(p / 100 * (n - 1)))))
        return s[idx]
    return {"n": n, "median": statistics.median(s), "mean": mean, "stdev": sd,
            "min": s[0], "max": s[-1], "p50": statistics.median(s),
            "p90": pct(90), "p95": pct(95), "p99": pct(99)}


def measure(fn, n: int, warmup: int = 5) -> tuple[list[float], list[float]]:
    """返回 (warmup 样本, 正式样本)，单位 ms。"""
    warm, out = [], []
    for i in range(warmup + n):
        t0 = time.perf_counter()
        fn()
        dt = (time.perf_counter() - t0) * 1000
        (warm if i < warmup else out).append(dt)
    return warm, out


def save(stage: str, payload: dict):
    path = os.path.join(RESULTS, f"stress-{stage}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"saved {path}")
    for name, d in payload.get("metrics", {}).items():
        print(f"  {name:12s} n={d['n']:3d} median={d['median']:7.1f} p95={d['p95']:7.1f} "
              f"mean={d['mean']:7.1f} sd={d['stdev']:6.1f} min={d['min']:7.1f} max={d['max']:7.1f}")


# ---- 阶段 ----
def stage_spawn(n: int):
    def call():
        subprocess.run([BSK, "status", "--json"], capture_output=True, timeout=60)
    warm, out = measure(call, n, warmup=5)
    save("spawn", {"stage": "spawn", "n": n, "unit": "ms",
                   "note": "bsk CLI 进程启动 + 命名管道 IPC + JSON 解析（不含浏览器动作）",
                   "warmup": stats(warm), "metrics": {"bsk status": stats(out)}})


def _bsk_session(url: str):
    from drivers.bsk import BskDriver
    from protocol import Action
    drv = BskDriver(tmp_dir=os.path.join(RESULTS, "tmp"))
    nav_ms = None
    t0 = time.perf_counter()
    obs = drv.execute(Action(type="navigate", target=url))
    nav_ms = (time.perf_counter() - t0) * 1000
    return drv, obs, nav_ms


def stage_bsk(tag: str, page: str, n: int):
    from protocol import Action
    srv, base = serve()
    try:
        drv, obs, nav_ms = _bsk_session(f"{base}{page}")
        metrics = {}
        meta = {"navigate_ms": nav_ms, "ref_count_at_open": len(obs.refs),
                "vom_bytes_at_open": len(obs.text.encode("utf-8"))}

        snap_w, snap = measure(lambda: drv.execute(Action(type="snapshot")), n)
        metrics["snapshot"] = stats(snap)
        meta["snapshot_bytes"] = len(drv.execute(Action(type="snapshot")).text.encode("utf-8"))

        refs = drv.execute(Action(type="snapshot")).refs
        fill_ref = next((r.id for r in refs if r.kind in ("textbox", "searchbox")), None)
        click_ref = next((r.id for r in refs if r.kind == "button"), None)

        if fill_ref:
            _, s = measure(lambda: drv.execute(Action(type="fill", target=fill_ref, value="bench")), n)
            metrics[f"fill {fill_ref}"] = stats(s)
        if click_ref:
            _, s = measure(lambda: drv.execute(Action(type="click", target=click_ref)), n)
            metrics[f"click {click_ref}"] = stats(s)
        if fill_ref:
            _, s = measure(lambda: drv.execute(Action(type="read", target=fill_ref)), n)
            metrics[f"read {fill_ref}"] = stats(s)

        _, s = measure(lambda: drv.execute(Action(type="observe")), max(10, n // 2))
        metrics["observe"] = stats(s)
        _, s = measure(lambda: drv.execute(Action(type="evaluate", value="1+1")), max(10, n // 2))
        metrics["evaluate"] = stats(s)
        _, s = measure(lambda: drv.execute(
            Action(type="screenshot", artifact=os.path.join(RESULTS, "tmp", f"{tag}.png"))),
            max(5, n // 5))
        metrics["screenshot"] = stats(s)

        # 漂移：按顺序切成前后两半比较中位数
        half = len(snap) // 2
        drift = {"snapshot_first_half": statistics.median(snap[:half]) if half else None,
                 "snapshot_second_half": statistics.median(snap[half:]) if half else None}

        save(tag, {"stage": tag, "n": n, "unit": "ms", "backend": "bsk",
                   "page": page, "meta": meta, "warmup": stats(snap_w),
                   "metrics": metrics, "drift": drift})
        drv.close()
    finally:
        srv.shutdown()
        subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=30)


def stage_pw(tag: str, page: str, n: int):
    from drivers.browser import BrowserDriver
    from protocol import Action
    srv, base = serve()
    drv = BrowserDriver(tmp_dir=os.path.join(RESULTS, "tmp"), headless=True)
    try:
        t0 = time.perf_counter()
        obs = drv.execute(Action(type="navigate", target=f"{base}{page}"))
        nav_ms = (time.perf_counter() - t0) * 1000
        metrics = {}
        meta = {"navigate_ms": nav_ms, "ref_count_at_open": len(obs.refs),
                "vom_bytes_at_open": len(obs.text.encode("utf-8")),
                "headless": True}

        snap_w, snap = measure(lambda: drv.execute(Action(type="snapshot")), n)
        metrics["snapshot"] = stats(snap)
        refs = drv.execute(Action(type="snapshot")).refs
        meta["snapshot_bytes"] = len(drv.execute(Action(type="snapshot")).text.encode("utf-8"))

        fill_ref = next((r.id for r in refs if r.kind in ("textbox", "searchbox")), None)
        click_ref = next((r.id for r in refs if r.kind == "button"), None)
        if fill_ref:
            _, s = measure(lambda: drv.execute(Action(type="fill", target=fill_ref, value="bench")), n)
            metrics[f"fill {fill_ref}"] = stats(s)
        if click_ref:
            _, s = measure(lambda: drv.execute(Action(type="click", target=click_ref)), n)
            metrics[f"click {click_ref}"] = stats(s)
        if fill_ref:
            _, s = measure(lambda: drv.execute(Action(type="read", target=fill_ref)), n)
            metrics[f"read {fill_ref}"] = stats(s)
        _, s = measure(lambda: drv.execute(Action(type="observe")), max(10, n // 2))
        metrics["observe"] = stats(s)
        _, s = measure(lambda: drv.execute(Action(type="evaluate", value="1+1")), max(10, n // 2))
        metrics["evaluate"] = stats(s)
        _, s = measure(lambda: drv.execute(
            Action(type="screenshot", artifact=os.path.join(RESULTS, "tmp", f"pw-{tag}.png"))),
            max(5, n // 5))
        metrics["screenshot"] = stats(s)

        half = len(snap) // 2
        drift = {"snapshot_first_half": statistics.median(snap[:half]) if half else None,
                 "snapshot_second_half": statistics.median(snap[half:]) if half else None}
        save(tag, {"stage": tag, "n": n, "unit": "ms", "backend": "playwright",
                   "page": page, "meta": meta, "warmup": stats(snap_w),
                   "metrics": metrics, "drift": drift})
    finally:
        drv.close()
        srv.shutdown()


def stage_sync(n: int):
    """bsk cooperate sync 在页面未变化时的快路径（缓存复用）。"""
    from drivers.bsk import BskDriver
    from protocol import Action
    srv, base = serve()
    try:
        drv, _, _ = _bsk_session(f"{base}/real")
        def sync():
            drv._sync()
        warm, out = measure(sync, n, warmup=5)
        save("sync", {"stage": "sync", "n": n, "unit": "ms",
                      "note": "cooperate sync：目标策略上下文刷新，页面未变化",
                      "warmup": stats(warm), "metrics": {"cooperate sync": stats(out)}})
        drv.close()
    finally:
        srv.shutdown()
        subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=30)


def stage_mcp(n: int):
    """探针：bsk mcp 常驻进程的每调用开销（MCP over stdio）。"""
    out = {"stage": "mcp", "n": n, "unit": "ms"}
    proc = subprocess.Popen([BSK, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            errors="replace", bufsize=1)
    try:
        def rpc(msg, timeout=20.0):
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError("mcp 进程无输出（可能已退出）")
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if obj.get("id") == msg.get("id"):
                    return obj
            raise TimeoutError("mcp 响应超时")

        t0 = time.perf_counter()
        init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "ucu-bench", "version": "0"}}})
        out["initialize_ms"] = (time.perf_counter() - t0) * 1000
        out["server_info"] = (init.get("result") or {}).get("serverInfo")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()
        tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t.get("name") for t in (tools.get("result") or {}).get("tools", [])]
        out["tool_count"] = len(names)
        out["tools_sample"] = names[:25]
        snap_tool = next((x for x in names if "snapshot" in (x or "").lower()), None)
        out["snapshot_tool"] = snap_tool
        if snap_tool:
            srv, base = serve()
            try:
                rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                     "params": {"name": next((x for x in names if "open" in (x or "").lower()),
                                             snap_tool),
                                "arguments": {"url": f"{base}/real"}}}, timeout=90)
                def call_snap():
                    rpc({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                         "params": {"name": snap_tool, "arguments": {}}}, timeout=60)
                warm, samples = measure(call_snap, n, warmup=3)
                out["metrics"] = {f"mcp {snap_tool}": stats(samples)}
                out["warmup"] = stats(warm)
            finally:
                srv.shutdown()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
        subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=30)
    save("mcp", out)


def _png_info(path: str) -> dict:
    """读 PNG 头拿宽高（IHDR），用于图像 token 估算。"""
    with open(path, "rb") as f:
        head = f.read(33)
    w = int.from_bytes(head[16:20], "big")
    h = int.from_bytes(head[20:24], "big")
    return {"width": w, "height": h, "bytes": os.path.getsize(path)}


_TILES = 512
_TOKENS_PER_TILE = 170  # 提供商相关经验值，仅作估算，非分词器实测


def stage_tokens():
    """token 消耗：VOM 快照 vs 原始 DOM、截断、变化快路径、图像观察。"""
    import tiktoken
    from protocol import Action, observation_to_dict
    enc = tiktoken.get_encoding("cl100k_base")

    def tok(text: str) -> int:
        return len(enc.encode(text or ""))

    out = {"stage": "tokens", "unit": "tokens(cl100k_base)", "pages": {}}
    srv, base = serve()
    try:
        for page in ("/small", "/real"):
            key = page.strip("/")
            out["pages"][key] = {}

            # --- bsk ---
            from drivers.bsk import BskDriver
            d = BskDriver(tmp_dir=os.path.join(RESULTS, "tmp"))
            try:
                d.execute(Action(type="navigate", target=f"{base}{page}"))
                snap = d.execute(Action(type="snapshot"))
                red = d.execute(Action(type="snapshot"))
                env_full = json.dumps(observation_to_dict(red), ensure_ascii=False)
                html_obs = d.execute(Action(type="evaluate",
                                            value="document.documentElement.outerHTML"))
                # 驱动会截断 evaluate 文本，测原始 DOM 必须直取完整返回
                raw_html_out = d._run(["evaluate", *d._session_args(),
                                       "document.documentElement.outerHTML", "--unverified"],
                                      timeout=120)
                html_val = raw_html_out.get("value") or ""
                if not html_val:
                    try:
                        html_val = json.loads(html_obs.text).get("value", "")
                    except json.JSONDecodeError:
                        html_val = html_obs.text
                # bsk step 的原始响应（含动作后整页观测）vs 本驱动裁剪后的返回
                click_ref = next((r.id for r in snap.refs if r.kind == "button"), None)
                step_raw_tokens = None
                step_driver_tokens = None
                if click_ref:
                    raw_step = d._run(["step", *d._session_args(), "--action", "click",
                                       "--params", json.dumps({"ref": click_ref[1:]})],
                                      timeout=120)
                    step_raw_tokens = tok(json.dumps(raw_step, ensure_ascii=False))
                    step_driver_tokens = tok(d.execute(
                        Action(type="click", target=click_ref)).text)
                capped = d._run(["snapshot", *d._session_only_args(), "--max-tokens", "200"])
                cached_env = json.dumps({"kind": "snapshot", "text": "",
                                         "refs": [], "meta": {"unchanged": True}},
                                        ensure_ascii=False)
                shot = d.execute(Action(type="screenshot",
                                        artifact=os.path.join(RESULTS, "tmp", f"tok-bsk-{key}.png")))
                out["pages"][key]["bsk"] = {
                    "refs": len(snap.refs),
                    "vom_tokens": tok(snap.text),
                    "vom_chars": len(snap.text),
                    "envelope_tokens": tok(env_full),
                    "raw_dom_tokens": tok(html_val),
                    "tokens_per_ref": round(tok(snap.text) / max(1, len(snap.refs)), 1),
                    "capped200_tokens": tok(capped.get("text", "")),
                    "capped200_refs": len(d._parse_refs(capped.get("text", ""))),
                    "capped_truncated": capped.get("truncated"),
                    "step_raw_tokens": step_raw_tokens,
                    "step_driver_tokens": step_driver_tokens,
                    "unchanged_envelope_tokens": tok(cached_env),
                    "screenshot": {**_png_info(shot.artifact),
                                   "est_image_tokens": (
                                       -(-_png_info(shot.artifact)["width"] // _TILES) *
                                       -(-_png_info(shot.artifact)["height"] // _TILES)
                                       * _TOKENS_PER_TILE)},
                }
            finally:
                d.close()
                subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=30)

            # --- playwright ---
            from drivers.browser import BrowserDriver
            b = BrowserDriver(tmp_dir=os.path.join(RESULTS, "tmp"), headless=True)
            try:
                b.execute(Action(type="navigate", target=f"{base}{page}"))
                snap = b.execute(Action(type="snapshot"))
                env_full = json.dumps(observation_to_dict(snap), ensure_ascii=False)
                html_val = b.execute(Action(type="evaluate",
                                            value="document.documentElement.outerHTML")).text
                cached = b.execute(Action(type="snapshot", meta={"cache": True}))
                cached_env = json.dumps(observation_to_dict(cached), ensure_ascii=False)
                shot = b.execute(Action(type="screenshot",
                                        artifact=os.path.join(RESULTS, "tmp", f"tok-pw-{key}.png")))
                info = _png_info(shot.artifact)
                out["pages"][key]["playwright"] = {
                    "refs": len(snap.refs),
                    "vom_tokens": tok(snap.text),
                    "vom_chars": len(snap.text),
                    "envelope_tokens": tok(env_full),
                    "raw_dom_tokens": tok(html_val),
                    "tokens_per_ref": round(tok(snap.text) / max(1, len(snap.refs)), 1),
                    "unchanged_envelope_tokens": tok(cached_env),
                    "unchanged_flag": bool(cached.meta.get("unchanged")),
                    "screenshot": {**info,
                                   "est_image_tokens": (
                                       -(-info["width"] // _TILES) *
                                       -(-info["height"] // _TILES) * _TOKENS_PER_TILE)},
                }
            finally:
                b.close()

        # --- 单步动作载荷（模型侧发出的 JSON）---
        out["action_payload_tokens"] = {
            "click": tok('{"type":"click","target":"@e12"}'),
            "fill": tok('{"type":"fill","target":"@e7","value":"abc"}'),
            "snapshot": tok('{"type":"snapshot"}'),
        }
        # --- 10 步任务投影（由实测单步尺寸推导，非独立测量）---
        proj = {}
        for page in ("/small", "/real"):
            key = page.strip("/")
            for backend in ("bsk", "playwright"):
                d = out["pages"][key][backend]
                full = d["envelope_tokens"]
                cheap = d["unchanged_envelope_tokens"]
                proj[f"{key}/{backend}"] = {
                    "A_每步全量重读": full * 10,
                    "B_首次全量+9次未变化": full + cheap * 9,
                    "saved_pct": round(100 * (1 - (full + cheap * 9) / (full * 10)), 1),
                }
        out["task_projection_10_steps"] = proj
        save("tokens", {"stage": "tokens", "n": 1, "unit": "tokens",
                        "metrics": {}, "detail": out})
        print(json.dumps(out, ensure_ascii=False, indent=2)[:6000])
    finally:
        srv.shutdown()


def report():
    files = sorted(f for f in os.listdir(RESULTS) if f.startswith("stress-") and f.endswith(".json"))
    rows = []
    for f in files:
        d = json.load(open(os.path.join(RESULTS, f), encoding="utf-8"))
        for name, m in (d.get("metrics") or {}).items():
            rows.append({"stage": d["stage"], "metric": name, **m})
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    with open(os.path.join(RESULTS, "stress-summary.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="")
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.report:
        report()
        return
    {
        "spawn": lambda: stage_spawn(a.n),
        "bsk-small": lambda: stage_bsk("bsk-small", "/small", a.n),
        "bsk-real": lambda: stage_bsk("bsk-real", "/real", a.n),
        "pw-small": lambda: stage_pw("pw-small", "/small", a.n),
        "pw-real": lambda: stage_pw("pw-real", "/real", a.n),
        "sync": lambda: stage_sync(a.n),
        "mcp": lambda: stage_mcp(max(10, a.n // 2)),
        "tokens": stage_tokens,
    }[a.stage]()


if __name__ == "__main__":
    main()
