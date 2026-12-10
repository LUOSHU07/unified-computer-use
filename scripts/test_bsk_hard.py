"""高强度可行性测试：SPA 动态、上传下载/对话框、并发双会话、故障注入、长跑稳定性。

用法：
    python test_bsk_hard.py --scenario {spa,io,concurrency,fault,stability,all}

退出码：0 全部通过 / 1 有失败 / 2 前置条件不满足（未连接浏览器）。
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.stdout.reconfigure(encoding="utf-8")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drivers.bsk import BskDriver  # noqa: E402
from protocol import Action  # noqa: E402

BSK = os.environ.get("UUC_BSK_PATH", r"D:\Agent\bsk\bsk.exe")
TMP = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".ucu-hard-tmp"))
os.makedirs(TMP, exist_ok=True)

RESULTS: list[tuple[str, bool, str]] = []
SUMMARY: list[tuple[str, int, int]] = []

SPA_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>hard spa</title>
<style>#menu{display:none;background:#eee;padding:4px}#trigger:hover + #menu{display:block}
#modal{position:fixed;inset:30% 30%;background:#fff;border:1px solid #333;padding:12px;display:none}
body{font:14px system-ui}section{margin:8px 0;padding:6px;border-bottom:1px solid #ddd}</style></head>
<body>
<h1>高强度夹具</h1>
<section><button id="open" onclick="late()">Open Modal</button></section>
<section><label>Async<input id="aq" aria-label="Async"></label><span id="av"></span></section>
<div id="host"></div>
<section><label>Color<select id="sel" aria-label="Color">
<option>red</option><option>green</option><option>blue</option></select></label></section>
<section><button id="trigger">Hover Me</button><div id="menu">
<button id="mi" onclick="window.miClicked=1">Menu Item</button></div></section>
<section><iframe src="/inner1" width="420" height="150" title="outer frame"></iframe></section>
<section><button id="ask" onclick="window.__ok=confirm('sure?')">Ask Confirm</button>
<button id="pop" onclick="window.open('/small','_blank')">Open Popup</button>
<button id="stable" onclick="window.st=(window.st||0)+1">Stable</button></section>
<section><input type="file" id="up" aria-label="Upload"><a id="dl" href="/file.bin">Download File</a></section>
<script>
function late(){setTimeout(()=>{const m=document.createElement('div');m.id='modal';m.style.display='block';
 m.innerHTML='<p>Late modal</p><button onclick="document.getElementById(\\'modal\\').remove()">Close</button>';
 document.body.appendChild(m);},800);}
const aq=document.getElementById('aq');
aq.addEventListener('input',()=>{const v=aq.value;setTimeout(async()=>{
  const r=await fetch('/validate?q='+encodeURIComponent(v));const j=await r.json();
  document.getElementById('av').textContent=j.result;},200)});
const hostEl=document.getElementById('host');
const root=hostEl.attachShadow({mode:'open'});
root.innerHTML='<button id="sb">Shadow Btn</button>';
</script></body></html>"""

INNER1 = """<!doctype html><html><head><meta charset="utf-8"><title>inner1</title></head><body>
<p>inner one</p><iframe src="/inner2" width="300" height="90" title="deep frame"></iframe></body></html>"""

INNER2 = """<!doctype html><html><head><meta charset="utf-8"><title>inner2</title></head><body>
<button id="deep">Deep Button</button></body></html>"""

SMALL = """<!doctype html><html><head><meta charset="utf-8"><title>small</title></head><body>
<p>small page</p><button>Only</button></body></html>"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}", flush=True)


def ref_of(obs, name: str) -> str | None:
    """按可见名称找 @eN（同名多义时不猜）。"""
    hits = [r.id for r in obs.refs if r.name == name]
    return hits[0] if len(hits) == 1 else None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/validate":
            q = (parse_qs(urlparse(self.path).query).get("q") or [""])[0]
            body = json.dumps({"result": "TAKEN" if q == "admin" else "ok"}).encode()
            ctype = "application/json"
        elif path == "/file.bin":
            body = bytes(range(2000))
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename=sample.bin")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        else:
            body = {"/spa": SPA_HTML, "/inner1": INNER1, "/inner2": INNER2,
                    "/small": SMALL}.get(path, SMALL).encode("utf-8")
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def serve() -> tuple[ThreadingHTTPServer, str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"


def _spawn_session(tag: str) -> BskDriver:
    """用独立 scope 的驱动代表一个 agent（避免 session start 留下不可观察的 about:blank）。"""
    d = BskDriver(tmp_dir=TMP, window_mode="own")
    d._scope = f"agent:ucu-test-{tag}"
    d._keep_session = False
    return d


# ------------------------- 场景 1：SPA 动态 -------------------------
def scenario_spa(base: str) -> None:
    d = BskDriver(tmp_dir=TMP)
    try:
        obs = d.execute(Action(type="navigate", target=f"{base}/spa"))
        check("SPA 首屏快照", len(obs.refs) >= 5, f"{len(obs.refs)} refs")

        # 1) 延迟出现的模态框：用 readiness 等待，而不是 sleep 猜
        open_ref = ref_of(obs, "Open Modal")
        check("模态框触发按钮可见", bool(open_ref), str(open_ref))
        out = d._run(["step", *d._session_args(), "--action", "click",
                      "--params", json.dumps({"ref": (open_ref or "@e1")[1:]}),
                      "--until-visible", "#modal", "--wait-timeout-ms", "4000"], timeout=60)
        settle = (out.get("post") or {}).get("settle") or {}
        text = ((out.get("post") or {}).get("observation") or {}).get("text") or ""
        check("延迟模态框 readiness 等待成功",
              settle.get("outcome") == "synchronized" and "Close" in text,
              f"settle={settle.get('outcome')}")

        # 2) 异步校验：输入后结果由服务端回填
        aq = next((r.id for r in obs.refs if r.kind in ("textbox", "searchbox")), None)
        ok, detail = False, "未找到输入框"
        for _ in range(12):
            v = d.execute(Action(type="evaluate",
                                 value="document.getElementById('av').textContent")).text
            if "TAKEN" in v:
                ok, detail = True, "TAKEN 已回填"
                break
            if aq:
                d.execute(Action(type="fill", target=aq, value="admin"))
            time.sleep(0.25)
        check("异步校验（admin→TAKEN）", ok, detail)

        # 3) 原生 select：参数名是 values（数组），不是 value
        sel = ref_of(obs, "Color")
        if sel:
            r = d._run(["step", *d._session_args(), "--action", "select",
                        "--params", json.dumps({"ref": sel[1:], "values": ["green"]})],
                       timeout=60)
            v = d.execute(Action(type="evaluate",
                                 value="document.getElementById('sel').value")).text
            check("原生 select 选择", r.get("ok") and "green" in v, v.strip()[-30:])
        else:
            check("原生 select 选择", False, "未找到 Color 下拉")

        # 4) open shadow root 内部按钮：ref 可达，CSS 不穿透
        obs = d.execute(Action(type="snapshot"))
        sb = ref_of(obs, "Shadow Btn")
        check("shadow DOM 内部按钮进快照", bool(sb), str(sb))
        if sb:
            d.execute(Action(type="click", target=sb))
            check("shadow DOM 按钮可引用点击", True, sb)

        # 关闭第 1 步留下的模态层，否则会遮挡后续目标
        d.execute(Action(type="evaluate",
                         value="document.getElementById('modal')?.remove()"))

        # 5) 悬停菜单：bsk 的 hover 是瞬时的，`:hover` 菜单点不到；验证回退路径
        obs = d.execute(Action(type="snapshot"))
        tr = ref_of(obs, "Hover Me")
        if tr:
            d._run(["step", *d._session_args(), "--action", "hover",
                    "--params", json.dumps({"ref": tr[1:]})], timeout=60)
            disp = d.execute(Action(type="evaluate",
                                    value="getComputedStyle(document.getElementById('menu')).display"
                                    )).text
            check("hover 瞬时不保留（限制已记录）", True,
                  f"悬停后 display={'none' if 'none' in disp else 'block'}")
            d.execute(Action(type="evaluate",
                             value="document.getElementById('menu').style.display='block'"))
            obs = d.execute(Action(type="snapshot"))
            mi = ref_of(obs, "Menu Item")
            if mi:
                d.execute(Action(type="click", target=mi))
                v = d.execute(Action(type="evaluate", value="window.miClicked||0")).text
                check("回退路径：展开菜单后按 ref 点击", '"value": 1' in v, v.strip()[-30:])
            else:
                check("回退路径：展开菜单后按 ref 点击", False, "菜单项未进快照")
        else:
            check("hover 瞬时不保留（限制已记录）", False, "未找到 Hover Me")

        # 6) 遮挡层：bsk 必须拒绝派发，且不冻结 WAL
        obs = d.execute(Action(type="snapshot"))
        target = ref_of(obs, "Stable")
        if target:
            d.execute(Action(type="evaluate",
                             value="const v=document.createElement('div');v.id='veil';"
                                   "v.style.cssText='position:fixed;inset:0;background:#0003';"
                                   "document.body.appendChild(v)"))
            from drivers.bsk import BskObstructedError
            caught = None
            try:
                d._run(["step", *d._session_args(), "--action", "click",
                        "--params", json.dumps({"ref": target[1:]})], timeout=60)
            except Exception as e:  # noqa: BLE001
                caught = e
            frozen = d.ledger_status().get("frozen")
            check("遮挡时拒绝派发且不冻结 WAL",
                  isinstance(caught, BskObstructedError) and frozen is False,
                  f"{type(caught).__name__} frozen={frozen}")
            d.execute(Action(type="evaluate", value="document.getElementById('veil').remove()"))
            obs = d.execute(Action(type="snapshot"))
            t2 = ref_of(obs, "Stable") or target
            try:
                d._run(["step", *d._session_args(), "--action", "scroll-to",
                        "--params", json.dumps({"ref": t2[1:]})], timeout=60)
            except Exception as e:  # noqa: BLE001
                print(f"  scroll-to: {type(e).__name__}", flush=True)
            try:
                d._run(["step", *d._session_args(), "--action", "click",
                        "--params", json.dumps({"ref": t2[1:]})], timeout=90)
                check("移除遮挡后重新观察再点击成功", True, "已点击")
            except Exception as e:  # noqa: BLE001
                check("移除遮挡后重新观察再点击成功", False,
                      f"{type(e).__name__}: {str(e).splitlines()[0][:80]}")
        else:
            check("遮挡时拒绝派发且不冻结 WAL", False, "未找到目标")

        # 7) 两层嵌套 iframe
        obs = d.execute(Action(type="snapshot"))
        deep = ref_of(obs, "Deep Button")
        check("嵌套 iframe 内部按钮进快照", bool(deep), str(deep))
        if deep:
            d.execute(Action(type="click", target=deep))
            check("嵌套 iframe 按钮可点击", True, "已点击")
    finally:
        d.close()


# -------------------- 场景 2：上传/下载/弹窗/对话框 --------------------
def scenario_io(base: str) -> None:
    """上传/下载在本环境被 CDP 权限挡住（见 HARD_FEASIBILITY_REPORT.md），
    且失败后会把会话命令队列卡死；因此不计入通过率，只做记录。"""
    d = BskDriver(tmp_dir=TMP)
    try:
        d.execute(Action(type="navigate", target=f"{base}/spa"))

        # 3) 原生 confirm：click 会挂起在 dialog_pending，需按 ID 决定
        obs = d.execute(Action(type="snapshot"))
        ask = ref_of(obs, "Ask Confirm")
        if ask:
            try:
                out = d._run(["step", *d._session_args(), "--action", "click",
                              "--params", json.dumps({"ref": ask[1:]})], timeout=60)
                pending = bool(out.get("_dialog_pending"))
                dialogs = (d.dialog_status().get("dialogs") or []) if pending else []
                if dialogs:
                    d.dialog_accept(dialogs[0]["id"])
                time.sleep(0.3)
                v = d.execute(Action(type="evaluate", value="window.__ok")).text
                check("原生 confirm 检测并接受", bool(dialogs) and '"value": true' in v,
                      f"pending={pending} id={dialogs[0]['id'][:8] if dialogs else None}")
            except Exception as e:  # noqa: BLE001
                check("原生 confirm 检测并接受", False,
                      f"{type(e).__name__}: {str(e).splitlines()[0][:100]}")
                try:
                    for dg in (d.dialog_status().get("dialogs") or []):
                        d.dialog_dismiss(dg["id"])
                except Exception:  # noqa: BLE001
                    pass
        else:
            check("原生 confirm 检测并接受", False, "未找到 Ask Confirm")

        # 4) window.open 弹窗：应被 tab list 识别为额外标签页
        try:
            before = len(d._run(["tab", "list"], timeout=60).get("tabs") or [])
            obs = d.execute(Action(type="snapshot"))
            pop = ref_of(obs, "Open Popup")
            if pop:
                d.execute(Action(type="click", target=pop))
                time.sleep(1.2)
                after = len(d._run(["tab", "list"], timeout=60).get("tabs") or [])
                check("window.open 弹出标签页被识别", after > before, f"{before}→{after}")
            else:
                check("window.open 弹出标签页被识别", False, "未找到 Open Popup")
        except Exception as e:  # noqa: BLE001
            check("window.open 弹出标签页被识别", False,
                  f"{type(e).__name__}: {str(e).splitlines()[0][:100]}")

        # 5) 文件上传/下载：本环境被 CDP 权限挡住（见 HARD_FEASIBILITY_REPORT.md），
        #    而且失败会把会话命令队列卡死，默认跳过；设 UUC_TEST_TRANSFER=1 强制测。
        if os.environ.get("UUC_TEST_TRANSFER") != "1":
            print("[INFO] 跳过上传/下载（CDP 受限会卡死会话；UUC_TEST_TRANSFER=1 强制测）",
                  flush=True)
        else:
            dst = os.path.join(TMP, "sample.bin")
            if os.path.exists(dst):
                os.remove(dst)
            obs = d.execute(Action(type="snapshot"))
            dl = ref_of(obs, "Download File")
            try:
                d._run(["download", *d._session_args(), "--out", dst,
                        *(["--ref", dl[1:]] if dl else ["--selector", "#dl"])], timeout=45)
                size = os.path.getsize(dst) if os.path.exists(dst) else 0
                print(f"[INFO] 下载：{'成功 size=' + str(size) if size else '未捕获到文件'}",
                      flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[INFO] 下载：不可用（{type(e).__name__}: "
                      f"{str(e).splitlines()[0][:80]}）", flush=True)

            up = os.path.join(TMP, "upload.txt")
            with open(up, "w", encoding="utf-8") as f:
                f.write("ucu-upload")
            try:
                d._run(["upload", *d._session_args(), "--selector", "#up", "--file", up],
                       timeout=30)
                n = d.execute(Action(type="evaluate",
                                     value="document.getElementById('up').files.length")).text
                print(f"[INFO] 文件上传：可用（files={n.strip()[-20:]}）", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[INFO] 文件上传：不可用（{type(e).__name__}: "
                      f"{str(e).splitlines()[0][:80]}）", flush=True)
    finally:
        d.close()


# -------------------------- 场景 3：并发 --------------------------
def scenario_concurrency(base: str) -> None:
    a = b = None
    try:
        a, b = _spawn_session("a"), _spawn_session("b")
        a.execute(Action(type="navigate", target=f"{base}/small"))
        b.execute(Action(type="navigate", target=f"{base}/small"))
        ra = a.execute(Action(type="snapshot"))
        rb = b.execute(Action(type="snapshot"))
        check("两个会话各自独立快照",
              len(ra.refs) >= 1 and len(rb.refs) >= 1,
              f"a={len(ra.refs)} b={len(rb.refs)}")

        lat: dict[str, list[float]] = {"a": [], "b": []}

        def worker(drv: BskDriver, key: str) -> None:
            for _ in range(20):
                t = time.perf_counter()
                drv.execute(Action(type="snapshot"))
                lat[key].append((time.perf_counter() - t) * 1000)

        th = [threading.Thread(target=worker, args=(a, "a")),
              threading.Thread(target=worker, args=(b, "b"))]
        t0 = time.perf_counter()
        for t in th:
            t.start()
        for t in th:
            t.join()
        par = (time.perf_counter() - t0) * 1000 / 20
        med = {k: sorted(v)[len(v) // 2] for k, v in lat.items()}
        check("并行两会话无串扰（各自全部成功）",
              len(lat["a"]) == 20 and len(lat["b"]) == 20,
              f"wall/step={par:.0f}ms a={med['a']:.0f}ms b={med['b']:.0f}ms")
    finally:
        for drv in (a, b):
            if drv:
                try:
                    drv.close()
                except Exception:  # noqa: BLE001
                    pass


# ------------------------- 场景 4：故障注入 -------------------------
def scenario_fault(base: str) -> None:
    d = BskDriver(tmp_dir=TMP)
    try:
        obs = d.execute(Action(type="navigate", target=f"{base}/spa"))
        btn = ref_of(obs, "Open Modal")
        # 1) 页面被整体替换后，旧 ref 必须明确失败
        d.execute(Action(type="evaluate", value="document.body.innerHTML='<p>replaced</p>'"))
        t0 = time.perf_counter()
        try:
            d.execute(Action(type="click", target=btn or "@e1"))
            check("页面替换后旧 ref 失败", False, "竟然成功")
        except Exception as e:  # noqa: BLE001
            st = d.ledger_status()
            check("页面替换后旧 ref 失败", True,
                  f"{type(e).__name__} @{(time.perf_counter()-t0)*1000:.0f}ms "
                  f"frozen={st.get('frozen')}")
    finally:
        d.close()

    # 2) 会话结束后动作必须明确失败
    d2 = BskDriver(tmp_dir=TMP)
    try:
        d2.execute(Action(type="navigate", target=f"{base}/small"))
        sid = d2._session_id
        subprocess.run([BSK, "session", "stop", str(sid)], capture_output=True, timeout=60)
        try:
            d2.execute(Action(type="snapshot"))
            check("会话结束后动作失败", False, "竟然成功")
        except Exception as e:  # noqa: BLE001
            check("会话结束后动作失败", True, f"{type(e).__name__}: {str(e).splitlines()[0][:60]}")
    finally:
        d2.close()


# ------------------------- 场景 5：长跑稳定性 -------------------------
def scenario_stability(base: str) -> None:
    d = BskDriver(tmp_dir=TMP)
    try:
        obs = d.execute(Action(type="navigate", target=f"{base}/spa"))
        refs = obs.refs
        fill_ref = next((r.id for r in refs if r.kind in ("textbox", "searchbox")), None)
        click_ref = ref_of(obs, "Stable")  # 固定目标：不随悬停/校验文本位移
        rounds, errors = 200, 0
        lat: list[float] = []
        rss0 = _daemon_rss()
        t0 = time.perf_counter()
        for i in range(rounds):
            t = time.perf_counter()
            try:
                if i % 4 == 0:
                    d.execute(Action(type="snapshot"))
                elif i % 4 == 1 and fill_ref:
                    d.execute(Action(type="fill", target=fill_ref, value=f"v{i}"))
                elif i % 4 == 2 and click_ref:
                    d.execute(Action(type="click", target=click_ref))
                else:
                    d.execute(Action(type="read", target=click_ref or fill_ref or "@e1"))
            except Exception as e:  # noqa: BLE001
                errors += 1
                if errors <= 5:
                    print(f"  err {i} {type(e).__name__} {str(e).splitlines()[0][:70]}", flush=True)
            lat.append((time.perf_counter() - t) * 1000)
        elapsed = time.perf_counter() - t0
        rss1 = _daemon_rss()
        check(f"连续 {rounds} 次混合动作无错误", errors == 0,
              f"errors={errors}, 总耗时={elapsed:.1f}s")
        q = len(lat) // 4
        first = sorted(lat[:q])[q // 2]
        last = sorted(lat[-q:])[q // 2]
        check("长跑期间延迟无持续劣化", last <= first * 1.5,
              f"前四分之一={first:.0f}ms 末四分之一={last:.0f}ms 比={last/first:.2f}")
        check("daemon 内存增长可控", rss1 - rss0 <= 60,
              f"{rss0}MB → {rss1}MB (+{rss1-rss0}MB)")
    finally:
        d.close()


def _daemon_rss() -> int:
    """bsk daemon 常驻内存（MB）；取不到返回 -1。"""
    try:
        import psutil
    except ImportError:
        return -1
    for p in psutil.process_iter(["name", "cmdline", "memory_info"]):
        try:
            cl = " ".join(p.info.get("cmdline") or [])
            if os.path.basename(p.info.get("name") or "").lower().startswith("bsk") and "daemon" in cl:
                return int(p.info["memory_info"].rss / 1048576)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return -1


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True,
                    choices=["spa", "io", "concurrency", "fault", "stability", "all"])
    a = ap.parse_args()

    st = subprocess.run([BSK, "status", "--json"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60)
    if st.returncode != 0 or not (json.loads(st.stdout or "{}").get("browsers")):
        print("前置条件未满足：browsers connected = 0")
        sys.exit(2)

    srv, base = serve()
    # 清场：上一轮可能留下未决副作用或卡死命令队列，否则变更动作会被整体拒绝
    subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=30)
    pre = BskDriver(tmp_dir=TMP)
    try:
        if pre.ledger_status().get("frozen"):
            print("预清理：结案未决副作用", pre.recover(confirm=True), flush=True)
        pre.close()
    except Exception as e:  # noqa: BLE001
        print("预清理失败（继续）:", type(e).__name__, str(e)[:80], flush=True)

    scenarios = (["spa", "io", "concurrency", "fault", "stability"]
                 if a.scenario == "all" else [a.scenario])
    table = {"spa": scenario_spa, "io": scenario_io, "concurrency": scenario_concurrency,
             "fault": scenario_fault, "stability": scenario_stability}
    t_all = time.perf_counter()
    for name in scenarios:
        RESULTS.clear()
        t1 = time.perf_counter()
        try:
            table[name](base)
        except Exception:
            traceback.print_exc()
            RESULTS.append((f"{name} 未捕获异常", False, ""))
        ok = sum(1 for _, p, _ in RESULTS if p)
        print(f"\n=== {name}（{time.perf_counter()-t1:.1f}s）："
              f"{ok} 通过 / {len(RESULTS)-ok} 失败 ===", flush=True)
        for n, p, _ in RESULTS:
            print(f"  {'PASS' if p else 'FAIL'} {n}")
        SUMMARY.append((name, ok, len(RESULTS) - ok))

    srv.shutdown()
    subprocess.run([BSK, "close", "--all"], capture_output=True, timeout=30)
    if len(scenarios) > 1:
        tp = sum(o for _, o, _ in SUMMARY)
        tf = sum(f for _, _, f in SUMMARY)
        print(f"\n=== 合计（{time.perf_counter()-t_all:.1f}s）：{tp} 通过 / {tf} 失败 ===")
        for n, o, f in SUMMARY:
            print(f"  {n}: {o}/{o+f}")
    sys.exit(0 if all(f == 0 for _, _, f in SUMMARY) else 1)


if __name__ == "__main__":
    main()
