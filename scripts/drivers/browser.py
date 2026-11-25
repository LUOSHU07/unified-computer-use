"""浏览器驱动：Playwright 后端，复用本机 Edge / Chrome（自动探测）。

定位寻址：@eN 引用 / CSS 选择器 / role= 语义定位器。
"""
from __future__ import annotations

import os
import re

from playwright.sync_api import sync_playwright

from protocol import Action, Observation, Ref

_SELECTOR = 'a,button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],[role="checkbox"]'
_ROLE_TARGET = re.compile(r"^role=([a-zA-Z0-9_-]+)(?:\s+name=(.+))?$")

_CANDIDATE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def find_browser() -> str:
    """探测 Edge/Chrome 可执行文件。顺序：环境变量 → 常见路径 → 注册表。"""
    candidates = list(_CANDIDATE_PATHS)  # 局部复制，避免每次调用污染模块级列表
    # 1. 环境变量
    for var in ("UUC_BROWSER_PATH", "EDGE_PATH", "CHROME_PATH"):
        p = os.environ.get(var)
        if p and os.path.isfile(p):
            return p
    # 2. 常见安装路径
    user = os.environ.get("USERNAME", "")
    if user:
        candidates.append(rf"C:\Users\{user}\AppData\Local\Google\Chrome\Application\chrome.exe")
    for p in candidates:
        if os.path.isfile(p):
            return p
    # 3. Windows 注册表（仅 Windows）
    try:
        import winreg
        for hive, key in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
        ):
            try:
                with winreg.OpenKey(hive, key) as k:
                    v, _ = winreg.QueryValueEx(k, None)
                    if v and os.path.isfile(v):
                        return v
            except OSError:
                continue
    except ImportError:
        pass
    raise FileNotFoundError("未找到 Edge/Chrome，请设置环境变量 UUC_BROWSER_PATH 指向浏览器可执行文件")


class BrowserDriver:
    def __init__(self, tmp_dir: str, headless: bool = True, cdp_url: str | None = None):
        self.tmp_dir = tmp_dir
        os.makedirs(tmp_dir, exist_ok=True)
        # 默认 Temp 目录在受限环境里对 Node 驱动 mkdtemp 可能报 EPERM，改用受控目录
        os.environ["TMP"] = tmp_dir
        os.environ["TEMP"] = tmp_dir
        self._pw = sync_playwright().start()
        self._cdp_url = cdp_url
        # snapshot 时保存实际 ElementHandle；导航后失效，避免 DOM 变化导致序号误点
        self._ref_elements = []
        if cdp_url:
            # 接管已运行的浏览器：连接其 DevTools 端口，不新开进程
            self._browser = self._pw.chromium.connect_over_cdp(cdp_url)
            pages = self._browser.contexts[0].pages if self._browser.contexts else []
            self._page = pages[0] if pages else self._browser.new_page()
        else:
            self._browser = self._pw.chromium.launch(executable_path=find_browser(), headless=headless)
            self._page = self._browser.new_page()

    # ---- 动作分发 ----
    def execute(self, a: Action) -> Observation:
        handlers = {
            "navigate": self._navigate,
            "click": self._click,
            "fill": self._fill,
            "read": self._read,
            "press": self._press,
            "screenshot": self._screenshot,
            "snapshot": self._snapshot,
            "evaluate": self._evaluate,
        }
        fn = handlers.get(a.type)
        if fn is None:
            raise ValueError(f"browser driver 不支持动作: {a.type}")
        return fn(a)

    # ---- 各动作实现 ----
    def _clear_refs(self):
        refs, self._ref_elements = self._ref_elements, []
        for el in refs:
            try:
                el.dispose()
            except Exception:
                pass

    def _navigate(self, a: Action) -> Observation:
        self._page.goto(a.target, timeout=30000)
        self._clear_refs()  # 新页面中的 @eN 必须重新 snapshot，不能按序号复用
        return Observation(kind="text", text=self._page.title(), meta={"url": self._page.url})

    def _click(self, a: Action) -> Observation:
        self._resolve(a.target).click()
        return Observation(kind="text", text=f"clicked {a.target}")

    def _fill(self, a: Action) -> Observation:
        self._resolve(a.target).fill(a.value)
        return Observation(kind="text", text=f"filled {a.target}")

    def _read(self, a: Action) -> Observation:
        if not a.target:
            return Observation(kind="text", text=self._page.title())
        el = self._resolve(a.target)
        try:
            text = el.inner_text()
        except Exception:
            # 元素 detach、执行上下文销毁等错误必须继续可见，不能伪报空字符串。
            text = el.input_value()
        if not text:
            text = el.input_value()
        return Observation(kind="text", text=text)

    def _press(self, a: Action) -> Observation:
        if not a.value:
            raise ValueError("press 需要 value，例如 Control+A 或 Enter")
        self._page.keyboard.press(a.value)
        return Observation(kind="text", text=f"pressed {a.value}")

    def _screenshot(self, a: Action) -> Observation:
        path = a.artifact or os.path.join(self.tmp_dir, "shot.png")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._page.screenshot(path=path)
        return Observation(kind="screenshot", artifact=path)

    def _snapshot(self, a: Action) -> Observation:
        self._clear_refs()
        refs = []
        locator = self._page.locator(_SELECTOR)
        for i in range(locator.count()):
            el = locator.nth(i).element_handle()
            keep = False
            try:
                if not el.is_visible():
                    continue
                info = el.evaluate("""e => ({
                    tag: e.tagName.toLowerCase(),
                    role: e.getAttribute('role') || '',
                    name: (e.getAttribute('aria-label') || e.innerText || e.placeholder || e.getAttribute('name') || '').trim().slice(0, 40),
                    type: e.getAttribute('type') || ''
                })""")
                self._ref_elements.append(el)
                keep = True
                refs.append(Ref(id=f"@e{len(refs)+1}", kind=info["role"] or info["tag"],
                                name=info["name"], extra={"tag": info["tag"], "type": info["type"]}))
                if len(refs) >= 40:
                    break
            finally:
                if not keep:
                    el.dispose()
        text = "\n".join(f"[{i+1}] {r.kind} {r.name}" for i, r in enumerate(refs))
        return Observation(kind="snapshot", text=text, refs=refs,
                           meta={"count": len(refs), "ref_scope": "snapshot"})

    def _evaluate(self, a: Action) -> Observation:
        val = self._page.evaluate(a.value)
        return Observation(kind="text", text=str(val))

    # ---- 定位：@eN 引用 / CSS / role= 语义定位器 ----
    def _resolve(self, target: str):
        if not target:
            raise ValueError("该动作需要 target")
        if target.startswith("@e"):
            idx = int(target[2:]) - 1
            if idx < 0 or idx >= len(self._ref_elements):
                raise ValueError(f"引用 {target} 已失效或不存在，请重新 snapshot")
            return self._ref_elements[idx]
        # 文档约定 `role=button name=保存`；其余合法 Playwright selector 原样传递。
        match = _ROLE_TARGET.match(target)
        if match:
            role, name = match.groups()
            return self._page.get_by_role(role, name=name)
        return self._page.locator(target)

    def close(self):
        self._clear_refs()
        try:
            # 连接模式（CDP）下 Playwright 的 close() 只断开连接，不关闭远端浏览器
            self._browser.close()
        except Exception:
            pass
        try:
            self._pw.stop()
        except Exception:
            pass
