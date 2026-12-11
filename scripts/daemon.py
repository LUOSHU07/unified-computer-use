"""ucu daemon：常驻进程，持有浏览器 + 桌面运行时状态，跨客户端连接复用。

线协议：TCP 127.0.0.1，长度前缀 JSON（4 字节大端长度 + UTF-8 JSON）。
- 请求：动作 dict（同 protocol.action_to_dict）。
- 响应：{"ok": true, "observation": {...}} 或 {"ok": false, "error": "..."}。

意义：避免每个动作都付浏览器/应用启动成本（实测浏览器 ~1s、记事本 ~3.4s）。
"""
from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from protocol import action_from_dict, observation_to_dict
from runtime import UnifiedRuntime


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("对端关闭连接")
        buf += chunk
    return buf


def recv_msg(conn: socket.socket) -> dict:
    (length,) = struct.unpack(">I", _recv_exact(conn, 4))
    return json.loads(_recv_exact(conn, length).decode("utf-8"))


def send_msg(conn: socket.socket, obj: dict) -> None:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    conn.sendall(struct.pack(">I", len(data)) + data)


def _prewarm_fast_shot(rt: UnifiedRuntime) -> None:
    """在常驻进程里一次性建立 CDP 连接。

    Edge 对每个新 CDP 连接都要求人工确认「允许远程调试」。常驻 daemon 把这次确认
    集中在启动时完成，之后所有截图请求复用同一条 Playwright 连接——这是把快通道
    "固化"的关键；否则每个客户端进程都要重连一次、再点一次。

    常驻模式下默认启用（连接只建一次，代价可接受），并默认自动点掉授权框：
    用户启动本服务即表示接受该授权。需要完全手动时设 ``UUC_FAST_SHOT=0``。

    实测（example.com，同一标签页）：bsk 273 ms，CDP 140 ms。
    """
    if os.environ.get("UUC_FAST_SHOT", "").strip() == "0":
        print("[ucu] UUC_FAST_SHOT=0，截图走 bsk 原生路径", flush=True)
        return
    try:
        from drivers.fast_shot import FastShot, discover_cdp_url
    except ImportError:
        return
    url = os.environ.get("UUC_CDP_URL") or discover_cdp_url()
    if not url:
        print("[ucu] 未发现 CDP 端点，截图走 bsk 原生路径", flush=True)
        return
    # 常驻场景默认自动确认授权框；显式设置为 0 时保留手动确认
    if "UUC_AUTO_APPROVE_CDP" not in os.environ:
        os.environ["UUC_AUTO_APPROVE_CDP"] = "1"
    try:
        drv = rt._bsk_driver()
        drv._fast_shot = FastShot(url)
        if drv._fast_shot.connect():
            print(f"[ucu] CDP 快通道已就绪，截图复用此连接（连接 {drv._fast_shot.connect_ms:.0f} ms）",
                  flush=True)
        else:
            drv._fast_shot_disabled = True
            print(f"[ucu] CDP 快通道不可用，回退 bsk: {drv._fast_shot.last_error}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[ucu] CDP 预热异常，回退 bsk: {type(e).__name__}: {e}", flush=True)


def serve(port: int, work_dir: str, headless: bool = True, cdp_url: str | None = None) -> None:
    os.makedirs(work_dir, exist_ok=True)
    ready_file = os.path.join(work_dir, "daemon.ready")
    try:
        os.remove(ready_file)  # 清理上一次运行的残留标记
    except OSError:
        pass
    rt = UnifiedRuntime(work_dir, headless=headless, cdp_url=cdp_url)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(8)
        # 端口就绪后再打印，避免"listening"时实际还没 bind。
        print(f"[ucu] daemon listening on 127.0.0.1:{port} (workdir={work_dir})", flush=True)
        # 预热是同步的：期间进来的连接在 backlog 排队，预热完成后处理。
        _prewarm_fast_shot(rt)
        # 预热完成（含 CDP 快通道就绪或确认回退）后才写就绪标记，
        # 让 ensure-daemon 的"started"真正意味着"可以直接发请求，不再等预热"。
        with open(ready_file, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        while True:
            conn, _ = srv.accept()
            with conn:
                try:
                    req = recv_msg(conn)
                    a = action_from_dict(req)
                    obs = rt.execute(a)
                    resp = {"ok": True, "observation": observation_to_dict(obs)}
                except Exception as e:  # 错误统一回给客户端，不写死 daemon
                    resp = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                try:
                    send_msg(conn, resp)
                except OSError:
                    pass  # 客户端已断开（如探活连接），忽略


def call(port: int, action_dict: dict, timeout: float = 30.0) -> dict:
    """向运行中的 daemon 发一个动作，返回响应 dict。"""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as conn:
        send_msg(conn, action_dict)
        return recv_msg(conn)


def is_running(port: int) -> bool:
    """端口上是否已有 daemon 在监听（复用优先的判断依据）。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def start_detached(port: int, work_dir: str, headless: bool = True,
                   cdp_url: str | None = None) -> None:
    """detach 启动一个常驻 daemon，日志写到 <work_dir>/daemon.log。

    复用当前解释器与全部环境变量（含 PYTHONPATH），保证受限环境下
    playwright/uiautomation 依赖仍然可用。detach 后 daemon 独立于调用方存活。
    """
    scripts = os.path.dirname(os.path.abspath(__file__))
    ucu_py = os.path.join(scripts, "ucu.py")
    os.makedirs(work_dir, exist_ok=True)
    log_path = os.path.join(work_dir, "daemon.log")
    args = [sys.executable, "-u", ucu_py, "serve",
            "--port", str(port), "--workdir", work_dir]
    if not headless:
        args.append("--headed")
    if cdp_url:
        args += ["--cdp", cdp_url]
    kwargs = {"stdin": subprocess.DEVNULL}
    if os.name == "nt":
        # 完全脱离父进程 + 新进程组，避免父进程退出或 Ctrl+C 牵连 daemon
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    with open(log_path, "ab") as log:
        subprocess.Popen(args, cwd=scripts, stdout=log, stderr=log, **kwargs)


def wait_ready(work_dir: str, timeout: float = 60.0) -> bool:
    """轮询 <work_dir>/daemon.ready 直到 daemon 预热完成并开始服务。"""
    ready = os.path.join(work_dir, "daemon.ready")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(ready):
            return True
        time.sleep(0.2)
    return False
