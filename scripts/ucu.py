"""ucu：统一 computer-use CLI（通用入口）。

用法示例：
  ucu run --json '{"type":"navigate","target":"https://example.com"}'
  ucu run --driver desktop --json '{"type":"read"}'
  echo '{"type":"snapshot"}' | ucu run
  ucu serve --port 52810                 # 常驻 daemon（另开一个持久终端）
  ucu call --json '{"type":"snapshot"}'  # 向 daemon 发动作
  ucu session --workdir <dir>            # 有头交互式会话（逐行 JSON 动作 + 人工裁决门）
  ucu answer --workdir <dir> --id <id> --decision approve   # 应答人工裁决
  ucu doctor                             # 依赖自检

约定：stdout 只输出 JSON（run/call/session 逐行）；人工裁决提示走 stderr；exit 0/1。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 输出统一 UTF-8：管道/重定向下 Windows 默认 GBK 会让 emoji 崩溃、中文乱码，
# 破坏"stdout 只输出 JSON"的契约（与 verify.py 一致）。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

VERSION = "0.1.0"
DEFAULT_PORT = 52810


def _default_workdir() -> str:
    # 统一共享位置：同用户所有 agent 共用的默认 workdir，是 daemon 复用优先的前提
    # （ensure-daemon 按"同 workdir + 同端口"判断是否复用）。不用 %TEMP%（可能被磁盘
    # 清理清掉），用 %LOCALAPPDATA%（持久、同用户共享）。
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("USERPROFILE") or tempfile.gettempdir()
    return os.path.join(base, "ucu", "work")


def _load_action(args) -> dict:
    if getattr(args, "json_str", None):
        return json.loads(args.json_str)
    if getattr(args, "file", None):
        # utf-8-sig：容忍 Windows 编辑器写出的带 BOM 的 UTF-8 JSON 文件
        with open(args.file, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    # 无 --json / 无文件 → 从 stdin 读（管道或重定向）
    return json.load(sys.stdin)


def _emit_ok(observation: dict) -> int:
    print(json.dumps({"ok": True, "observation": observation}, ensure_ascii=False))
    return 0


def _emit_err(e: Exception) -> int:
    print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
    return 1


def _cmd_run(args) -> int:
    from protocol import action_from_dict, observation_to_dict
    from runtime import UnifiedRuntime
    try:
        d = _load_action(args)
        if args.driver in ("desktop", "browser"):
            m = d.get("meta")
            if not isinstance(m, dict):
                m = {}
                d["meta"] = m
            m["driver"] = args.driver
        a = action_from_dict(d)
        if getattr(args, "dry_run", False):
            from protocol import Observation, action_to_dict
            obs = Observation(
                kind="text",
                text=f"dry-run: 未执行 {a.type}（只校验并回显动作）",
                meta={"dry_run": True, "action": action_to_dict(a)},
            )
            return _emit_ok(observation_to_dict(obs))
        rt = UnifiedRuntime(work_dir=args.workdir, headless=not args.headed, cdp_url=args.cdp_url)
        try:
            obs = rt.execute(a)
            return _emit_ok(observation_to_dict(obs))
        finally:
            rt.close()
    except Exception as e:
        return _emit_err(e)


def _cmd_serve(args) -> int:
    from daemon import serve
    try:
        serve(args.port, args.workdir, headless=not args.headed, cdp_url=args.cdp_url)
        return 0
    except Exception as e:
        return _emit_err(e)


def _cmd_call(args) -> int:
    from daemon import call
    try:
        d = _load_action(args)
        resp = call(args.port, d)
        print(json.dumps(resp, ensure_ascii=False))
        return 0 if resp.get("ok") else 1
    except Exception as e:
        return _emit_err(e)


def _cmd_ensure_daemon(args) -> int:
    """确保 daemon 在运行（复用优先）。已在运行则直接复用，否则 detach 启动并等预热完成。

    复用同一 daemon 是 CDP 快通道"连接只建一次"的前提：每重启一次 daemon 就会
    重新建立 CDP 连接，Edge 就再弹一次"允许远程调试"。各 agent 任务开头调一次
    本命令，之后全程 `ucu call` 复用，弹框从"每次任务一次"降到"每次重启电脑/浏览器一次"。
    """
    from daemon import is_running, start_detached, wait_ready
    try:
        if is_running(args.port):
            print(json.dumps({"ok": True, "status": "reused", "port": args.port},
                             ensure_ascii=False))
            return 0
        start_detached(args.port, args.workdir, headless=not args.headed, cdp_url=args.cdp_url)
        if not wait_ready(args.workdir, timeout=args.timeout):
            raise RuntimeError(
                f"daemon 未在 {args.timeout:.0f}s 内就绪，"
                f"日志见 {os.path.join(args.workdir, 'daemon.log')}"
            )
        print(json.dumps({"ok": True, "status": "started", "port": args.port},
                         ensure_ascii=False))
        return 0
    except Exception as e:
        return _emit_err(e)


def _cmd_answer(args) -> int:
    """给人工裁决门写响应文件。独立于 daemon，避免 daemon 阻塞时无法受理。"""
    try:
        # 请求 id 由 uuid4().hex[:12] 生成（纯十六进制），任何分隔符/路径片段都非法，
        # 防止把调用方控制的 --id 拼进路径造成目录穿越写文件。
        if not re.fullmatch(r"[A-Za-z0-9_-]+", args.id):
            raise ValueError(f"非法请求 id: {args.id!r}（只允许字母数字、下划线、连字符）")
        resp_dir = os.path.join(args.workdir, "hre")
        os.makedirs(resp_dir, exist_ok=True)
        path = os.path.join(resp_dir, f"res_{args.id}.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"id": args.id, "decision": args.decision, "text": args.text or ""},
                      f, ensure_ascii=False)
        os.replace(tmp, path)  # 原子落盘，避免门轮询读到半写文件
        print(json.dumps({"ok": True, "id": args.id, "decision": args.decision}, ensure_ascii=False))
        return 0
    except Exception as e:
        return _emit_err(e)


def _cmd_handoff(args) -> int:
    """接管/交还浏览器控制权。人工随时调用，无需 agent 主动询问。"""
    from control import ControlChannel
    ch = ControlChannel(args.workdir)
    ch.handoff(args.to, note=args.note or "")
    print(json.dumps({"ok": True, "controller": args.to}, ensure_ascii=False))
    return 0


def _cmd_stop(args) -> int:
    """人工立即停止：置 stop 标志，未决的人工门等待立刻结束，后续动作被拒。"""
    from control import ControlChannel
    try:
        ch = ControlChannel(args.workdir)
        ch.request_stop(note=args.note or "")
        print(json.dumps({"ok": True, "stop": True, "controller": "human"},
                         ensure_ascii=False))
        return 0
    except Exception as e:
        return _emit_err(e)


def _cmd_session(args) -> int:
    """有头交互式会话：可见浏览器常驻，逐行 JSON 动作 → 观察，人工原语阻塞等 `ucu answer`。

    输入：stdin 逐行 JSON 动作（空行/# 注释跳过，`quit`/`exit` 退出）。
    输出：stdout 逐行 JSON 结果；人工裁决提示走 stderr（含应答用 id 与命令）。
    """
    from protocol import action_from_dict, observation_to_dict
    from runtime import UnifiedRuntime
    rt = UnifiedRuntime(work_dir=args.workdir, headless=args.headless, cdp_url=args.cdp_url)
    print(json.dumps({"event": "ready", "headed": not args.headless, "workdir": args.workdir,
                      "hre": os.path.join(args.workdir, "hre")}, ensure_ascii=False), flush=True)
    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line in ("quit", "exit"):
                break
            try:
                a = action_from_dict(json.loads(line))
            except Exception as e:
                print(json.dumps({"ok": False, "error": f"bad action: {e}"}, ensure_ascii=False), flush=True)
                continue
            try:
                obs = rt.execute(a)
                print(json.dumps({"ok": True, "observation": observation_to_dict(obs)},
                                 ensure_ascii=False), flush=True)
            except Exception as e:
                print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"},
                                 ensure_ascii=False), flush=True)
    finally:
        rt.close()
    return 0


def _cmd_doctor(args) -> int:
    checks = []
    checks.append(("python", sys.version.split()[0]))
    # playwright：不仅要能 import，还要有 Page.get_by_ref。
    # 只 import 就报 ok 会让 1.62.0 这类缺 API 的环境通过自检，
    # 随后所有 @eN 动作在 browser.py 里崩 AttributeError（交接单 P1）。
    try:
        import importlib.metadata as _md
        pw_ver = _md.version("playwright")
    except Exception:
        pw_ver = "unknown"
    try:
        import playwright  # noqa: F401
        from playwright.sync_api import Page as _Page
        if hasattr(_Page, "get_by_ref"):
            checks.append(("playwright", f"ok {pw_ver}"))
        else:
            checks.append((
                "playwright",
                f"MISSING get_by_ref (playwright {pw_ver}); @eN 动作不可用，"
                f"请 pip install -U 'playwright>=1.65'（实测 1.62.0 无、1.65.1 有）",
            ))
    except Exception as e:
        checks.append(("playwright", f"MISSING ({e})"))
    if sys.platform != "win32":
        checks.append(("uiautomation", f"skipped (non-Windows: {sys.platform})"))
    else:
        try:
            import uiautomation  # noqa: F401
            checks.append(("uiautomation", "ok"))
        except Exception as e:
            checks.append(("uiautomation", f"MISSING ({e})"))
    try:
        from drivers.browser import find_browser, find_bundled_chromium
        try:
            checks.append(("browser", find_browser()))
        except FileNotFoundError:
            bundled = find_bundled_chromium()
            if not bundled:
                raise
            checks.append(("browser", f"playwright bundled chromium: {bundled}"))
    except Exception as e:
        checks.append(("browser", f"MISSING ({e})"))
    ok = all(not value.startswith("MISSING") for _, value in checks)
    print(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False))
    return 0 if ok else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="ucu", description="统一 computer-use CLI（浏览器 + 桌面）")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="单次 in-process 执行动作")
    r.add_argument("--driver", choices=["auto", "browser", "desktop"], default="auto")
    r.add_argument("--workdir", default=_default_workdir())
    r.add_argument("--headed", action="store_true", help="有头模式（默认无头）")
    r.add_argument("--cdp", dest="cdp_url", default=None, help="接管已运行浏览器的 CDP 地址，如 http://localhost:9222")
    r.add_argument("--json", dest="json_str", default=None, help="动作 JSON 字符串")
    r.add_argument("--dry-run", action="store_true", help="演练：只校验并回显动作，不派发")
    r.add_argument("file", nargs="?", default=None, help="动作 JSON 文件路径")

    s = sub.add_parser("serve", help="启动常驻 daemon")
    s.add_argument("--port", type=int, default=DEFAULT_PORT)
    s.add_argument("--workdir", default=_default_workdir())
    s.add_argument("--headed", action="store_true")
    s.add_argument("--cdp", dest="cdp_url", default=None, help="接管已运行浏览器的 CDP 地址")

    c = sub.add_parser("call", help="向运行中的 daemon 发动作")
    c.add_argument("--port", type=int, default=DEFAULT_PORT)
    c.add_argument("--json", dest="json_str", default=None)
    c.add_argument("file", nargs="?", default=None)

    e = sub.add_parser("ensure-daemon", help="确保 daemon 在运行（复用优先，不在则 detach 启动）")
    e.add_argument("--port", type=int, default=DEFAULT_PORT)
    e.add_argument("--workdir", default=_default_workdir())
    e.add_argument("--headed", action="store_true", help="有头模式（默认无头）")
    e.add_argument("--cdp", dest="cdp_url", default=None, help="接管已运行浏览器的 CDP 地址")
    e.add_argument("--timeout", type=float, default=60.0, help="等待 daemon 就绪的秒数")

    a = sub.add_parser("answer", help="对人工裁决请求给出应答（approve/deny/done，写响应文件）")
    a.add_argument("--workdir", default=_default_workdir())
    a.add_argument("--id", required=True, help="请求 id（来自 req_<id>.json 或观察的 meta.id）")
    a.add_argument("--decision", required=True, choices=["approve", "deny", "done"])
    a.add_argument("--text", default="", help="给 agent 的说明文字")

    sess = sub.add_parser("session", help="有头交互式会话（可见浏览器 + 逐行 JSON 动作 + 人工裁决门）")
    sess.add_argument("--workdir", default=_default_workdir())
    sess.add_argument("--headless", action="store_true", help="无头模式（默认有头）")
    sess.add_argument("--cdp", dest="cdp_url", default=None, help="接管已运行浏览器的 CDP 地址")

    h = sub.add_parser("handoff", help="接管/交还浏览器控制权（--to human|agent）")
    h.add_argument("--workdir", default=_default_workdir())
    h.add_argument("--to", required=True, choices=["human", "agent"])
    h.add_argument("--note", default="", help="交还时给 agent 的说明")

    st = sub.add_parser("stop", help="人工立即停止（终止当前人工门等待，拒后续动作）；`handoff --to agent` 后恢复")
    st.add_argument("--workdir", default=_default_workdir())
    st.add_argument("--note", default="", help="停止原因（给 agent）")

    sub.add_parser("doctor", help="依赖自检")
    sub.add_parser("version", help="打印版本")

    args = p.parse_args(argv)
    if args.cmd == "run":
        return _cmd_run(args)
    if args.cmd == "serve":
        return _cmd_serve(args)
    if args.cmd == "call":
        return _cmd_call(args)
    if args.cmd == "ensure-daemon":
        return _cmd_ensure_daemon(args)
    if args.cmd == "answer":
        return _cmd_answer(args)
    if args.cmd == "session":
        return _cmd_session(args)
    if args.cmd == "handoff":
        return _cmd_handoff(args)
    if args.cmd == "stop":
        return _cmd_stop(args)
    if args.cmd == "doctor":
        return _cmd_doctor(args)
    if args.cmd == "version":
        print(VERSION)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
