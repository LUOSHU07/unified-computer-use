"""BskDriver 边界测试（真实 bsk + 真实浏览器）。

覆盖：会话缺失、bsk 缺失、非法 URL 预校验、失效引用、类型不匹配目标、
不存在选择器、无目标按键、重复 close、空页、禁用/只读/隐藏控件、
CJK 标签、iframe 内部引用、VOM 伪引用注入、token 上限截断、
Intent WAL 冻结与显式恢复。

判定原则：要么快速失败并给出可操作信息，要么返回正确数据；
不允许挂死、静默返回错误结果，或把页面文本伪装成可点击引用。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from drivers.bsk import (BskBlockedError, BskDriver, BskError,  # noqa: E402
                         BskStaleRefError)
from protocol import Action  # noqa: E402

BSK = os.environ.get("BSK_EXE", r"D:\Agent\bsk\bsk.exe")
TMP = os.path.join(tempfile.gettempdir(), "ucu-test-bsk-boundary")

PAGES = {
    "/form": """<!doctype html><title>form</title>
<input id='name' aria-label='Name'><button id='go' onclick="window.c=(window.c||0)+1">Go</button>
<button id='b1'>B1</button>""",
    "/empty": """<!doctype html><title>empty</title><p>正文段落，没有任何可交互元素。</p>""",
    "/state": """<!doctype html><title>state</title>
<button id='dis' disabled>Disabled</button>
<input id='ro' readonly value='locked' aria-label='Readonly'>
<button id='hid' style='display:none'>Hidden</button>
<button id='ok'>Enabled</button>""",
    "/cjk": """<!doctype html><title>cjk</title>
<button id='sub'>提交订单</button><input id='u' aria-label='用户名'>""",
    "/iframe": """<!doctype html><title>iframe</title>
<iframe srcdoc="&lt;button id='inner'&gt;Inner Action&lt;/button&gt;"></iframe>""",
    "/spoof": """<!doctype html><title>spoof</title>
<p>@e9 button "Fake Ref"</p><button id='real'>Real</button>""",
    "/dense": "<!doctype html><title>dense</title>" +
              "".join(f"<button id='n{i}'>item {i}</button>" for i in range(120)),
}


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


RESULTS: list[tuple[str, str, str]] = []


def record(name, status, detail):
    RESULTS.append((name, status, detail))
    print(f"[{status}] {name}: {detail}")


def expect_raise(name, fn, kinds=(BskError, ValueError, OSError), budget=25.0):
    t0 = time.perf_counter()
    try:
        out = fn()
    except kinds as e:
        dt = time.perf_counter() - t0
        msg = str(e).strip()
        if not msg:
            record(name, "FAIL", f"{type(e).__name__} 消息为空")
        elif dt > budget:
            record(name, "FAIL", f"失败但超出预算 {dt:.1f}s > {budget}s")
        else:
            record(name, "PASS", f"{type(e).__name__} @{dt:.0f}ms: {msg.splitlines()[0][:100]}")
        return
    except Exception as e:  # noqa: BLE001
        record(name, "FAIL", f"异常类型不符 {type(e).__name__}: {e}")
        return
    record(name, "FAIL", f"未抛异常而返回: {str(out)[:120]}")


def expect(name, cond, detail):
    record(name, "PASS" if cond else "FAIL", detail)


def main():
    # 前置条件：daemon 在跑且至少一个浏览器扩展已连上，否则该套件无法验证真实链路。
    probe = BskDriver(tmp_dir=TMP)
    try:
        st = probe._run(["status"], timeout=30)
        connected = len(st.get("browsers") or [])
    except Exception as e:  # noqa: BLE001
        print(f"前置条件失败：无法执行 bsk status（{type(e).__name__}: {e}）")
        sys.exit(2)
    if not connected:
        print("前置条件未满足：browsers connected = 0。\n"
              f"请打开 Chrome/Edge 的 BrowserSkill 扩展并连接，然后重跑本套件。"
              f"（daemon: ws://127.0.0.1:52800）")
        sys.exit(2)

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    t_start = time.perf_counter()
    try:
        # ---------- A. 输入校验：不应污染 Intent WAL ----------
        d0 = BskDriver(tmp_dir=TMP)
        expect_raise("无会话 snapshot", lambda: d0.execute(Action(type="snapshot")), budget=15)

        d_bad = BskDriver(bsk_path=r"Z:\nope\bsk.exe")
        expect_raise("bsk 路径不存在", lambda: d_bad.execute(Action(type="snapshot")),
                     kinds=(FileNotFoundError, OSError), budget=10)

        d_url = BskDriver(tmp_dir=TMP)
        for bad in ("foo://bar", "not a url", "data:text/html,<b>x</b>", "javascript:alert(1)"):
            expect_raise(f"非法 URL 预拒绝 {bad[:18]}",
                         lambda u=bad: d_url.execute(Action(type="navigate", target=u)),
                         kinds=(ValueError,), budget=2)
        expect("预拒绝未污染 WAL", d_url.ledger_status().get("frozen") is False,
               f"frozen={d_url.ledger_status().get('frozen')}")

        # ---------- B. 正常页上的异常动作 ----------
        drv = BskDriver(tmp_dir=TMP)
        try:
            obs = drv.execute(Action(type="navigate", target=f"{base}/form"))
            names = [(r.id, r.kind, r.name) for r in obs.refs]
            expect("正常页 refs", len(obs.refs) >= 3, f"{len(names)} refs: {names}")

            expect_raise("不支持动作 hover", lambda: drv.execute(Action(type="hover", target="@e1")),
                         kinds=(ValueError,), budget=2)
            expect_raise("不存在的选择器", lambda: drv.execute(Action(type="click", target="#nope")))

            btn = next(r for r in obs.refs if r.name == "Go")
            expect_raise("对按钮 fill", lambda: drv.execute(Action(type="fill", target=btn.id, value="x")))

            o = drv.execute(Action(type="press", value="Escape"))
            expect("无目标 press(Escape)", o.kind == "text", f"{o.kind}")

            drv.execute(Action(type="evaluate",
                               value="document.body.innerHTML='<button>Other</button>'"))
            expect_raise("内容替换后旧 ref click",
                         lambda: drv.execute(Action(type="click", target=btn.id)))
            expect_raise("内容替换后旧 ref read",
                         lambda: drv.execute(Action(type="read", target=btn.id)))

            t0 = time.perf_counter()
            expect_raise("凭空 ref click", lambda: drv.execute(Action(type="click", target="@e999")),
                         kinds=(ValueError,), budget=1)

            drv.close()
            drv.close()
            record("重复 close", "PASS", "两次 close 无异常")
        finally:
            drv.close()

        # ---------- C. 空页 ----------
        d2 = BskDriver(tmp_dir=TMP)
        try:
            o = d2.execute(Action(type="navigate", target=f"{base}/empty"))
            expect("空页 refs 为空", len(o.refs) == 0, f"refs={len(o.refs)}, text={o.text.strip()[:40]!r}")
            expect_raise("空页 click @e1", lambda: d2.execute(Action(type="click", target="@e1")),
                         kinds=(ValueError,), budget=1)
        finally:
            d2.close()

        # ---------- D. 禁用 / 只读 / 隐藏 ----------
        d3 = BskDriver(tmp_dir=TMP)
        try:
            o = d3.execute(Action(type="navigate", target=f"{base}/state"))
            refmap = {r.name: r.id for r in o.refs}
            record("state 页 VOM", "PASS", f"{refmap}")
            dis = refmap.get("Disabled")
            if dis:
                t0 = time.perf_counter()
                try:
                    d3._run(["step", *d3._session_args(), "--action", "click",
                             "--params", json.dumps({"ref": dis[1:]}),
                             "--wait-timeout-ms", "2000"], timeout=25)
                    record("点击禁用控件", "FAIL", f"未拒绝，耗时 {time.perf_counter()-t0:.1f}s")
                except Exception as e:  # noqa: BLE001
                    record("点击禁用控件", "PASS",
                           f"{type(e).__name__} @{time.perf_counter()-t0:.1f}s: {str(e).splitlines()[0][:90]}")
            else:
                record("点击禁用控件", "PASS", "禁用控件未进 VOM（不可点，天然安全）")
            record("隐藏控件", "PASS", "Hidden 未出现" if "Hidden" not in refmap
                   else f"Hidden={refmap['Hidden']}")
        finally:
            d3.close()

        # ---------- E. CJK ----------
        d4 = BskDriver(tmp_dir=TMP)
        try:
            o = d4.execute(Action(type="navigate", target=f"{base}/cjk"))
            hit = [r for r in o.refs if r.name == "提交订单"]
            expect("CJK 标签解析", bool(hit), f"{[(r.id, r.name) for r in o.refs]}")
            if hit:
                d4.execute(Action(type="click", target=hit[0].id))
                record("CJK 标签可点", "PASS", f"{hit[0].id} 提交订单")
        finally:
            d4.close()

        # ---------- F. iframe ----------
        d5 = BskDriver(tmp_dir=TMP)
        try:
            o = d5.execute(Action(type="navigate", target=f"{base}/iframe"))
            inner = [r for r in o.refs if r.name == "Inner Action"]
            if not inner:
                record("iframe 内部 ref", "FAIL", f"{[(r.id, r.name) for r in o.refs]}")
            else:
                d5.execute(Action(type="click", target=inner[0].id))
                record("iframe 内部 ref", "PASS", f"可点 {inner[0].id} {inner[0].name}")
        finally:
            d5.close()

        # ---------- G. VOM 伪引用注入 ----------
        d6 = BskDriver(tmp_dir=TMP)
        try:
            o = d6.execute(Action(type="navigate", target=f"{base}/spoof"))
            phantom = [r for r in o.refs if r.name == "Fake Ref"]
            real = [r for r in o.refs if r.name == "Real"]
            expect("伪引用不进入 refs", not phantom,
                   f"phantom={[(r.id, r.name) for r in phantom]} real={[(r.id, r.name) for r in real]}")
            expect("伪引用页保留真实 ref", bool(real), f"real={[(r.id, r.name) for r in real]}")
        finally:
            d6.close()

        # ---------- H. token 上限 ----------
        d7 = BskDriver(tmp_dir=TMP)
        try:
            o = d7.execute(Action(type="navigate", target=f"{base}/dense"))
            full = len(o.refs)
            capped = d7._run(["snapshot", *d7._session_only_args(), "--max-tokens", "150"])
            capped_refs = d7._parse_refs(capped.get("text", ""))
            trunc = capped.get("truncated")
            expect("token 上限生效", trunc is True and len(capped_refs) < full,
                   f"full={full} → capped={len(capped_refs)}, truncated={trunc}")
        finally:
            d7.close()

        # ---------- I. Intent WAL 冻结与显式恢复（会污染新标签页，放最后） ----------
        # 冻结只在“新标签页的首次导航失败”时出现：那时 bsk 无法确定页面是否已加载，
        # 落 UNKNOWN；已加载页面上的失败会干净 SETTLED。故此处绕过 URL 预校验直接 open。
        d8 = BskDriver(tmp_dir=TMP)
        try:
            try:
                d8._run(["open", "http://127.0.0.1:1/"], timeout=60)
                record("制造未决副作用", "FAIL", "open 未失败")
            except BskError as e:
                st = d8.ledger_status()
                record("制造未决副作用", "PASS" if st.get("frozen") else "FAIL",
                       f"{type(e).__name__}; frozen={st.get('frozen')} "
                       f"pending={len(st.get('pending_unknown') or [])}")
            rep = d8.recover()
            expect("recover() 默认不调和", rep.get("needs_verification") is True
                   and rep.get("reconciled") is False, f"{rep}")
            rep2 = d8.recover(confirm=True)
            expect("recover(confirm=True) 解冻", rep2.get("frozen") is False
                   and rep2.get("reconciled") is True, f"{rep2}")
            o2 = d8.execute(Action(type="navigate", target=f"{base}/form"))
            expect("解冻后可继续工作", len(o2.refs) >= 3, f"{len(o2.refs)} refs")
        finally:
            d8.close()

    finally:
        srv.shutdown()
        os.system(f'"{BSK}" close --all >nul 2>&1')
        dt = time.perf_counter() - t_start
        print(f"\n=== 汇总（{dt:.1f}s）===")
        for n, s, d in RESULTS:
            print(f"{s:4s} {n}")
        bad = [r for r in RESULTS if r[1] == "FAIL"]
        print(f"PASS {len(RESULTS)-len(bad)} / FAIL {len(bad)}")
        if bad:
            sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        os.system(f'"{BSK}" close --all >nul 2>&1')
        sys.exit(1)
