"""CDP 快速截图通道（同一浏览器上的加速路径）。

背景：bsk 后端的 screenshot 实测约 273 ms，常驻 CDP 约 110–154 ms，且复用连接后
无每次授权确认。对同一个标签页用 CDP 直接截图更快，尤其是批量截图。

本模块不替代 bsk 的操作能力——导航、点击、填表仍由 bsk 完成（复用真实窗口与
登录态），只有截图走这里。

端点发现顺序：
1. 环境变量 `UUC_CDP_URL`（显式覆盖，例如 `http://127.0.0.1:9222` 或 `ws://...`）
2. 浏览器的 `DevToolsActivePort` 文件（第一行端口，第二行 `/devtools/browser/<uuid>`）

第 2 条是关键：Edge/Chrome 在 `edge://inspect` 打开「允许远程调试」后会把端点写进
user-data-dir 下的 `DevToolsActivePort`。该服务器的 `/json/version` 返回 404，
所以必须用文件里的 `ws://` 直连——Playwright 的 `connect_over_cdp` 接受 ws:// 端点。
UUID 随浏览器重启变化，因此每次连接前重新读取，不要缓存固定 URL。

注意：不要用 `--remote-debugging-port` 启动旗标，实测它会压制 inspect 开关提供的服务器；
Edge 136+ 的默认 profile 也会忽略该旗标。

失败时调用方应回退到 bsk 原路径。
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

_CONNECT_TIMEOUT_S = 20.0  # 首次 attach 含浏览器端授权确认，实测可达 5 s
_SHOT_TIMEOUT_S = 10.0

# 截图时若命中这些关键词，说明连接已断裂（浏览器重启/目标关闭），应主动断开以便重连
_CONNECTION_ERROR_MARKERS = (
    "target closed", "browser has been closed", "connection closed",
    "protocol error", "target crashed", "channel closed",
    "ws closed", "browser closed",
)

# 常见 Chromium 的 user-data-dir 位置，按优先级
_PROFILE_CANDIDATES = (
    ("LOCALAPPDATA", "Microsoft/Edge/User Data"),
    ("LOCALAPPDATA", "Google/Chrome/User Data"),
    ("LOCALAPPDATA", "Chromium/User Data"),
)


def cdp_url_from_env() -> str | None:
    v = os.environ.get("UUC_CDP_URL", "").strip()
    return v or None


def _port_open(port: str) -> bool:
    """端口有监听才继续，避免对着过期端口干等握手超时。"""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=1.0):
            return True
    except (OSError, ValueError):
        return False


def discover_cdp_url() -> str | None:
    """从 DevToolsActivePort 读 ws:// 端点。UUID 每次重读，不缓存。"""
    for env_key, rel in _PROFILE_CANDIDATES:
        base = os.environ.get(env_key)
        if not base:
            continue
        f = Path(base) / rel / "DevToolsActivePort"
        if not f.exists():
            continue
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        if len(lines) < 2:
            continue
        port, path = lines[0].strip(), lines[1].strip()
        if not port.isdigit() or not path.startswith("/devtools/"):
            continue
        if not _port_open(port):
            continue
        return f"ws://127.0.0.1:{port}{path}"
    return None


def resolve_cdp_url() -> str | None:
    """是否使用 CDP 通道（单进程路径）。

    单进程里默认**不启用**：每个进程都要重新连接并等一次授权，得不偿失。
    只有显式设置 `UUC_CDP_URL` 或 `UUC_FAST_SHOT=1` 时才启用，此时才自动发现端点。

    常驻 daemon 不走这里——它在预热阶段直接创建 FastShot 并 connect()，
    之后所有截图复用同一条连接，所以常驻模式默认启用。
    """
    explicit = cdp_url_from_env()
    if explicit:
        return explicit
    if os.environ.get("UUC_FAST_SHOT", "").strip() in ("1", "true", "yes"):
        return discover_cdp_url()
    return None


def _auto_approve_enabled() -> bool:
    return os.environ.get("UUC_AUTO_APPROVE_CDP", "").strip().lower() in ("1", "true", "yes")


def approve_remote_debug_dialog(click: bool = True) -> bool:
    """点掉 Edge 的「是否允许远程调试?」授权框。

    Edge 对每个新 CDP 连接都弹这个确认框；它出现在 Edge 窗口所在显示器，
    多屏环境下常常在副屏、用户看不到，表现为连接一直卡在 <ws connecting>。

    只在 ``UUC_AUTO_APPROVE_CDP=1`` 时被调用——自动授予"外部应用完全控制浏览器"
    属于安全敏感操作，必须由使用者显式开启。
    返回是否找到了该对话框（click=False 时只探测）。
    """
    try:
        import uiautomation as auto
    except ImportError:
        return False

    # 直接在 Edge 窗口内按名称定位，避免遍历整棵树（那要几秒，会把连接超时耗尽）
    try:
        roots = auto.GetRootControl().GetChildren()
    except Exception:  # noqa: BLE001
        return False

    for w in roots:
        try:
            if w.ControlTypeName != "WindowControl":
                continue
            if "Chrome_WidgetWin" not in (w.ClassName or ""):
                continue
        except Exception:  # noqa: BLE001
            continue
        try:
            # 先确认这是远程调试授权框，避免误点其它对话框的「允许」
            title = w.TextControl(Name="是否允许远程调试?", searchDepth=25)
            if not title.Exists(0.35, False):
                continue
            btn = w.ButtonControl(Name="允许", searchDepth=25)
            if not btn.Exists(0.35, False):
                continue
            if click:
                btn.Click(simulateMove=False, waitTime=0.2)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def ensure_writable_tmp() -> str | None:
    """把临时目录切到一个确定可写的位置。

    Playwright 会在 TEMP 下建 playwright-artifacts-* 与 brain 等子目录。某些受限环境
    里父目录可写但子目录建不出来，表现为 connect 卡在 <ws connecting> 直到超时，
    而错误信息只显示 Timeout，掩盖真实原因。所以这里不做探测，直接切到专用目录。

    `UUC_TMP_DIR` 可显式指定。返回实际使用的目录。
    """
    # 默认放在当前工作目录而非用户目录：受限环境下 Playwright 的 Node 子进程
    # 在 C: 用户目录建临时目录会被拒（EPERM），同一步骤在 D: 工作区正常。
    target = Path(os.environ.get("UUC_TMP_DIR") or (Path.cwd() / ".ucu-tmp"))
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = Path(tempfile.mkdtemp(prefix=".probe-", dir=target))
        probe.rmdir()
    except OSError:
        return None
    current = os.environ.get("TEMP")
    if current and Path(current) == target:
        return str(target)
    for key in ("TMPDIR", "TEMP", "TMP"):
        os.environ[key] = str(target)
    # tempfile 在首次使用时缓存候选目录，需同步刷新
    tempfile.tempdir = str(target)
    return str(target)


def _norm(u: str) -> str:
    """用于匹配标签页的 URL 归一化：忽略结尾斜杠与 fragment。"""
    try:
        p = urlparse(u)
        host = (p.hostname or "").lower()
        path = (p.path or "/").rstrip("/") or "/"
        return f"{p.scheme}://{host}{path}"
    except ValueError:
        return u


def _is_connection_error(msg: str) -> bool:
    m = msg.lower()
    return any(k in m for k in _CONNECTION_ERROR_MARKERS)


class FastShot:
    """连接一次、复用连接，按 URL 找到目标标签页并截图。"""

    def __init__(self, cdp_url: str):
        self._cdp_url = cdp_url
        self._pw = None
        self._browser = None
        self._last_error: str | None = None
        self._connect_ms: float = 0.0
        self._ever_connected = False  # 是否曾成功连接过：用于区分"该停用"与"该重连"
        self._pool = None  # 独占线程：Playwright sync API 每个线程只允许一个实例

    @property
    def connect_ms(self) -> float:
        return self._connect_ms

    @property
    def connected(self) -> bool:
        """连接是否已建立。用于区分「端点不通」与「业务失败（找不到标签页等）」。"""
        return self._browser is not None

    @property
    def ever_connected(self) -> bool:
        """是否曾成功连接过。断连后 connected 变 False，但 ever_connected 仍 True，
        表示应该重连而非停用。"""
        return self._ever_connected

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def connect(self) -> bool:
        """在专用线程里建立连接（预热用）。返回是否成功，失败原因见 last_error。"""
        try:
            return self._submit(self._ensure)
        except Exception as e:  # noqa: BLE001
            self._last_error = f"连接调用失败: {type(e).__name__}: {e}"
            return False

    def _ensure(self) -> bool:
        if self._browser is not None:
            return True
        try:
            from playwright.sync_api import sync_playwright
        except Exception as e:  # noqa: BLE001
            self._last_error = f"playwright 不可用: {e}"
            return False
        try:
            t0 = time.perf_counter()
            ensure_writable_tmp()  # 受限环境下 TEMP 不可写会让 connect 报 EPERM
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(
                self._cdp_url, timeout=_CONNECT_TIMEOUT_S * 1000)
            dt = (time.perf_counter() - t0) * 1000
            self._connect_ms = dt
            self._ever_connected = True
            if dt > _CONNECT_TIMEOUT_S * 1000:
                self._last_error = f"连接耗时 {dt:.0f} ms，超过预期"
            return True
        except Exception as first_err:  # noqa: BLE001
            self._last_error = f"连接 {self._cdp_url} 失败: {first_err}"
            self._close_partial()
            # 显式给的 http 端点可能没有 /json/version（Edge 的 inspect 服务器返回 404）。
            # 此时改走 DevToolsActivePort 的 ws:// 直连再试一次。
            alt = discover_cdp_url()
            if alt and alt != self._cdp_url:
                try:
                    t0 = time.perf_counter()
                    self._pw = sync_playwright().start()
                    self._browser = self._pw.chromium.connect_over_cdp(
                        alt, timeout=_CONNECT_TIMEOUT_S * 1000)
                    self._connect_ms = (time.perf_counter() - t0) * 1000
                    self._cdp_url = alt
                    self._ever_connected = True
                    self._last_error = None
                    return True
                except Exception as e2:  # noqa: BLE001
                    self._last_error = f"直连 {alt} 也失败: {e2}"
                    self._close_partial()
            return False

    def _pages(self):
        out = []
        try:
            for ctx in self._browser.contexts:
                out.extend(ctx.pages)
        except Exception:  # noqa: BLE001
            pass
        return out

    def capture(self, target_url: str | None, out_path: str) -> bool:
        """对 URL 匹配的标签页截图。成功返回 True，任何异常返回 False（调用方回退）。

        Playwright 的 sync API 每个线程只能有一个实例：若调用方线程已经有 asyncio
        loop 在跑（例如常驻 daemon 里 BrowserDriver 已启动 Playwright），直接在
        当前线程 connect_over_cdp 会报 "using Playwright Sync API inside the asyncio
        loop"。所以所有 Playwright 调用都放到本对象独占的线程里执行。
        """
        try:
            return self._submit(self._capture_in_thread, target_url, out_path)
        except Exception as e:  # noqa: BLE001
            self._last_error = f"快通道调用失败: {type(e).__name__}: {e}"
            return False

    def _submit(self, fn, *args):
        """在专用线程执行 fn；仅在尚未连接时，在等待期间点掉授权框。

        已连接后不再查找该对话框——那次 UIA 遍历要遍历整棵窗口树，会给每张截图
        平白增加数秒。
        """
        fut = self._executor().submit(fn, *args)
        if _auto_approve_enabled() and self._browser is None:
            # 对话框通常在连接发起后一秒内弹出；UIA 定位一次约 2 秒，
            # 循环探测会把连接超时耗光，所以等一小段后只点一次。
            for delay in (1.2, 3.0):
                if fut.done():
                    break
                time.sleep(delay)
                if fut.done():
                    break
                if approve_remote_debug_dialog(click=True):
                    break
        # 内部最坏情况：首次连接 20s + fallback 20s + 截图 10s；再留 20s 余量，
        # 否则 future 先超时，真实错误被 "TimeoutError" 掩盖，且后台线程仍占着池子。
        return fut.result(timeout=_CONNECT_TIMEOUT_S * 2 + _SHOT_TIMEOUT_S + 20)

    def _executor(self):
        if self._pool is None:
            from concurrent.futures import ThreadPoolExecutor

            self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fastshot")
        return self._pool

    def _capture_in_thread(self, target_url: str | None, out_path: str) -> bool:
        if not self._ensure():
            return False
        want = _norm(target_url) if target_url else None
        pages = self._pages()
        chosen = None
        if want:
            for p in pages:
                try:
                    if _norm(p.url) == want:
                        chosen = p
                        break
                except Exception:  # noqa: BLE001
                    continue
        if chosen is None and not want and pages:
            # 未指定目标时取第一个可截图的页面（跳过 about:blank 之类的空页）
            for p in pages:
                try:
                    if p.url and not p.url.startswith("about:"):
                        chosen = p
                        break
                except Exception:  # noqa: BLE001
                    continue
        if chosen is None:
            self._last_error = (f"未找到 URL 匹配的标签页（{want}）；"
                                f"当前 {len(pages)} 个标签页")
            return False
        try:
            chosen.screenshot(path=out_path, timeout=_SHOT_TIMEOUT_S * 1000)
            return os.path.exists(out_path) and os.path.getsize(out_path) > 0
        except Exception as e:  # noqa: BLE001
            self._last_error = f"截图失败: {e}"
            # 连接断裂时主动断开，否则旧引用让 connected 恒 True，反复失败且不重连。
            # 本函数在工作线程内执行，_close_partial 里对 Playwright 的操作线程归属正确。
            if _is_connection_error(str(e)):
                self._close_partial()
            return False

    def _close_partial(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:  # noqa: BLE001
            pass
        self._browser = None
        self._pw = None

    def close(self) -> None:
        if self._pool is None:
            # 从未连接过：_browser/_pw 都是 None，直接清一次即可，不新建线程池
            self._close_partial()
            return
        # max_workers=1：清理任务排在当前任务之后执行；result() 等到两者都完成，
        # 再由 shutdown(wait=True) 收尾，避免非 daemon 线程阻止进程退出。
        try:
            self._pool.submit(self._close_partial).result(
                timeout=_CONNECT_TIMEOUT_S + _SHOT_TIMEOUT_S + 30)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._pool.shutdown(wait=True)
        finally:
            self._pool = None
