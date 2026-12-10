"""长任务测试：200 步连续业务流程，中途人为断开会话验证自愈续跑。

流程夹具（服务端持有状态，便于中断后按进度续跑）：
  /flow        表单（Name/Qty）+ 已提交列表，每行带 detail 链接
  POST /submit 记录一行并重定向回 /flow
  /item/<id>   详情页（name/qty + 返回链接）

每轮 8 步：snapshot → fill Name → fill Qty → click Submit → snapshot 校验行数
          → click detail → read 详情 → click 返回
指标：每步成功率、延迟分位、token 累计（驱动侧）、daemon 内存、窗口数、中断恢复。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tiktoken  # noqa: E402

from drivers.bsk import BskDriver  # noqa: E402
from protocol import Action  # noqa: E402

BSK = os.environ.get("UUC_BSK_PATH", r"D:\Agent\bsk\bsk.exe")
ENC = tiktoken.get_encoding("cl100k_base")
TMP = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".ucu-longrun"))
os.makedirs(TMP, exist_ok=True)

ROWS: list[dict] = []
LOCK = threading.Lock()


def page_flow() -> str:
    with LOCK:
        rows = list(ROWS)
    items = "".join(
        f'<li id="row-{r["id"]}">{r["id"]} {r["name"]} x{r["qty"]} '
        f'<a href="/item/{r["id"]}">detail</a></li>' for r in rows)
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>flow</title></head><body>
<h1>Long Task Flow</h1>
<form method="post" action="/submit">
<label>Name<input name="name" aria-label="Name"></label>
<label>Qty<input name="qty" aria-label="Qty"></label>
<button type="submit">Submit</button></form>
<p id="count">count={len(rows)}</p>
<ul id="rows">{items}</ul></body></html>"""


def page_item(i: int) -> str:
    with LOCK:
        r = next((x for x in ROWS if x["id"] == i), None)
    if not r:
        return "<!doctype html><html><body><p>missing</p></body></html>"
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>item {i}</title></head>"
            f"<body><h1>Item {i}</h1><p id='name'>{r['name']}</p><p id='qty'>{r['qty']}</p>"
            f"<a href='/flow'>Back</a></body></html>")


class H(BaseHTTPRequestHandler):
    def _send(self, body: str, code: int = 200) -> None:
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/item/"):
            try:
                self._send(page_item(int(self.path.rsplit("/", 1)[-1])))
            except ValueError:
                self._send("<html><body>bad id</body></html>", 400)
        elif self.path.startswith("/state"):
            with LOCK:
                self._send(json.dumps({"rows": ROWS}, ensure_ascii=False))
        else:
            self._send(page_flow())

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8", "replace")
        q = parse_qs(body)
        name = (q.get("name") or [""])[0]
        qty = (q.get("qty") or ["0"])[0]
        with LOCK:
            ROWS.append({"id": len(ROWS) + 1, "name": name, "qty": qty})
        self.send_response(303)
        self.send_header("Location", "/flow")
        self.end_headers()

    def log_message(self, *a) -> None:
        pass


def ref_of(obs, name: str, last: bool = False) -> str | None:
    """按可见名找引用；多义时默认拒绝，last=True 取最后一个（列表里"最新一行"）。"""
    hits = [r.id for r in obs.refs if r.name == name]
    if not hits:
        return None
    if last:
        return hits[-1]
    return hits[0] if len(hits) == 1 else None


def toks(o) -> int:
    payload = json.dumps({"kind": o.kind, "text": o.text,
                          "refs": [[r.id, r.kind, r.name] for r in o.refs]},
                         ensure_ascii=False)
    return len(ENC.encode(payload))


def daemon_rss() -> int:
    try:
        import psutil
    except ImportError:
        return -1
    for p in psutil.process_iter(["name", "cmdline", "memory_info"]):
        try:
            cl = " ".join(p.info.get("cmdline") or [])
            if "bsk" in (p.info.get("name") or "").lower() and "daemon" in cl:
                return int(p.info["memory_info"].rss / 1048576)
        except Exception:  # noqa: BLE001
            continue
    return -1


def edge_windows() -> int:
    try:
        import uiautomation as auto
    except ImportError:
        return -1
    n = 0
    for w in auto.GetRootControl().GetChildren():
        try:
            if w.ControlTypeName == "WindowControl" and "Chrome_WidgetWin" in (w.ClassName or ""):
                n += 1
        except Exception:  # noqa: BLE001
            continue
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=25, help="业务轮数，每轮 8 步")
    ap.add_argument("--interrupt-at", type=int, default=12, help="第几轮后人为断开会话；0 表示不中断")
    ap.add_argument("--json-out", default=os.path.join(TMP, "longrun.json"))
    a = ap.parse_args()

    st = subprocess.run([BSK, "status", "--json"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60)
    if st.returncode != 0 or not (json.loads(st.stdout or "{}").get("browsers")):
        print("前置条件未满足：browsers connected = 0")
        sys.exit(2)

    subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=60)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    with LOCK:
        ROWS.clear()

    lat: list[float] = []
    errors: list[dict] = []
    steps = 0
    token_total = 0
    rss0 = daemon_rss()
    win0 = edge_windows()
    recovered = 0
    t_start = time.perf_counter()

    d = BskDriver(tmp_dir=TMP, window_mode="own")

    def step(act: Action):
        """统一计时 + token 统计，返回 observation。"""
        nonlocal steps, token_total
        t0 = time.perf_counter()
        o = d.execute(act)
        lat.append((time.perf_counter() - t0) * 1000)
        steps += 1
        token_total += toks(o)
        return o

    try:
        step(Action(type="navigate", target=f"{base}/flow"))

        for rd in range(1, a.rounds + 1):
            name, qty = f"item-{rd}", str(rd)
            try:
                # 1) 观察
                obs = step(Action(type="snapshot"))
                n_ref, q_ref = ref_of(obs, "Name"), ref_of(obs, "Qty")
                sub_ref = ref_of(obs, "Submit")
                # 2-3) 填表
                if n_ref:
                    step(Action(type="fill", target=n_ref, value=name))
                if q_ref:
                    step(Action(type="fill", target=q_ref, value=qty))
                # 4) 提交（表单 POST → 303 重定向）：跳转瞬间 bsk 可能无输出退出，
                #    此时动作是否生效未知——不重放，改为观察后校验。
                submit_uncertain = False
                if sub_ref:
                    try:
                        step(Action(type="click", target=sub_ref))
                    except Exception as e:  # noqa: BLE001
                        submit_uncertain = True
                        errors.append({"round": rd, "step": "submit",
                                       "detail": f"{type(e).__name__}: {str(e).splitlines()[0][:70]}"})
                # 5) 校验行数（无论提交是否报错都看真实状态）
                obs = step(Action(type="snapshot"))
                if f"count={rd}" not in obs.text:
                    errors.append({"round": rd, "step": "count",
                                   "detail": f"行数未增长（提交{'未知' if submit_uncertain else '已知'}）"})
                # 6) 进最新一行详情
                det = ref_of(obs, "detail", last=True)
                if not det:
                    errors.append({"round": rd, "step": "detail", "detail": "未找到 detail 链接"})
                    continue
                step(Action(type="click", target=det))
                # 7) 读详情
                o = step(Action(type="read", target="#name"))
                if name not in o.text:
                    errors.append({"round": rd, "step": "read",
                                   "detail": f"详情不含 {name}: {o.text.strip()[:60]}"})
                # 8) 返回
                back = ref_of(step(Action(type="snapshot")), "Back")
                if back:
                    step(Action(type="click", target=back))
                else:
                    errors.append({"round": rd, "step": "back", "detail": "未找到 Back"})
            except Exception as e:  # noqa: BLE001
                errors.append({"round": rd, "step": "exception",
                               "detail": f"{type(e).__name__}: {str(e).splitlines()[0][:90]}"})

            if a.interrupt_at and rd == a.interrupt_at:
                print(f"  [中断] 第 {rd} 轮后结束会话，验证自愈", flush=True)
                subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=60)
                d._session_id = None
                d._context_id = None
                d._observation_id = None
                d._refs = []
                try:
                    d.execute(Action(type="navigate", target=f"{base}/flow"))
                    recovered += 1
                except Exception as e:  # noqa: BLE001
                    errors.append({"round": rd, "step": "recover",
                                   "detail": f"{type(e).__name__}: {str(e).splitlines()[0][:90]}"})

            if rd % 5 == 0:
                print(f"  第 {rd}/{a.rounds} 轮  步数={steps}  错误={len(errors)}  "
                      f"token={token_total}  rss={daemon_rss()}MB  窗口={edge_windows()}",
                      flush=True)

        # 终态校验：服务端行数应等于轮数
        with LOCK:
            final_rows = len(ROWS)
        ok_final = final_rows == a.rounds
    finally:
        d.close()
        srv.shutdown()

    elapsed = time.perf_counter() - t_start
    lat_sorted = sorted(lat)
    n = len(lat_sorted)
    summary = {
        "rounds": a.rounds,
        "steps": steps,
        "elapsed_s": round(elapsed, 1),
        "steps_per_s": round(steps / elapsed, 2),
        "errors": len(errors),
        "error_detail": errors[:20],
        "recovered_sessions": recovered,
        "server_rows": final_rows,
        "final_ok": ok_final,
        "latency_ms": {
            "p50": round(lat_sorted[n // 2], 1),
            "p95": round(lat_sorted[min(n - 1, int(n * 0.95))], 1),
            "max": round(lat_sorted[-1], 1),
            "mean": round(statistics.fmean(lat_sorted), 1),
        },
        "tokens_driver_side": token_total,
        "tokens_per_step": round(token_total / max(1, steps), 1),
        "daemon_rss_mb": {"start": rss0, "end": daemon_rss()},
        "edge_windows": {"start": win0, "end": edge_windows()},
    }
    with open(a.json_out, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print("\n=== 长任务结果 ===")
    for k in ("rounds", "steps", "elapsed_s", "steps_per_s", "errors",
              "recovered_sessions", "server_rows", "final_ok",
              "tokens_driver_side", "tokens_per_step"):
        print(f"  {k}: {summary[k]}")
    print(f"  延迟 p50/p95/max: {summary['latency_ms']['p50']}/"
          f"{summary['latency_ms']['p95']}/{summary['latency_ms']['max']} ms")
    print(f"  daemon 内存: {summary['daemon_rss_mb']}")
    print(f"  Edge 窗口: {summary['edge_windows']}")
    if errors:
        print("  前几条错误:")
        for e in errors[:5]:
            print(f"    轮 {e['round']} {e['step']}: {e['detail']}")
    print(f"  结果文件: {a.json_out}")
    sys.exit(0 if ok_final and not errors else 1)


if __name__ == "__main__":
    main()
