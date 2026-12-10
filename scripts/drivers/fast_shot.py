"""CDP 快速截图通道（可选加速路径）。

背景：bsk 后端的 screenshot 实测约 2000 ms，且与页面内容无关（空白页同样 2 秒），
成本在扩展侧捕获链路；同一页面经 Playwright 只需约 174 ms。二者差 11 倍。

本模块提供一个**可选**的快通道：连到同一个浏览器的 DevTools 端点，用 CDP 直接截图。
它不替代 bsk 的操作能力——导航、点击、填表仍由 bsk 完成（复用真实窗口与登录态），
只有截图走这里。

启用条件：环境变量 `UUC_CDP_URL`，例如 `http://127.0.0.1:9222`。
未设置、连不上、找不到标签页，或截图失败时，调用方应回退到 bsk 原路径。

关于 Chromium 的限制：Chrome/Edge 136+ 在默认 profile 上忽略 --remote-debugging-*；
144+ 需在 chrome://inspect/#remote-debugging 手动允许。所以这条通道默认关闭，
由使用者显式开启。
"""

from __future__ import annotations

import os
import sys
import time
from urllib.parse import urlparse

_CONNECT_TIMEOUT_S = 3.0
_SHOT_TIMEOUT_S = 10.0


def cdp_url_from_env() -> str | None:
    v = os.environ.get("UUC_CDP_URL", "").strip()
    return v or None


def _norm(u: str) -> str:
    """用于匹配标签页的 URL 归一化：忽略结尾斜杠与 fragment。"""
    try:
        p = urlparse(u)
        host = (p.hostname or "").lower()
        path = (p.path or "/").rstrip("/") or "/"
        return f"{p.scheme}://{host}{path}"
    except ValueError:
        return u


class FastShot:
    """连接一次、复用连接，按 URL 找到目标标签页并截图。"""

    def __init__(self, cdp_url: str):
        self._cdp_url = cdp_url
        self._pw = None
        self._browser = None
        self._last_error: str | None = None

    @property
    def last_error(self) -> str | None:
        return self._last_error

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
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(self._cdp_url)
            dt = (time.perf_counter() - t0) * 1000
            if dt > _CONNECT_TIMEOUT_S * 1000:
                self._last_error = f"连接耗时 {dt:.0f} ms，超过预期"
            return True
        except Exception as e:  # noqa: BLE001
            self._last_error = f"连接 {self._cdp_url} 失败: {e}"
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
        """对 URL 匹配的标签页截图。成功返回 True，任何异常返回 False（调用方回退）。"""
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
        if chosen is None:
            self._last_error = (f"未找到 URL 匹配的标签页（{want}）；"
                                f"当前 {len(pages)} 个标签页")
            return False
        try:
            chosen.screenshot(path=out_path, timeout=_SHOT_TIMEOUT_S * 1000)
            return os.path.exists(out_path) and os.path.getsize(out_path) > 0
        except Exception as e:  # noqa: BLE001
            self._last_error = f"截图失败: {e}"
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
        self._close_partial()
