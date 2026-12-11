"""统一运行时门面：把浏览器 / 桌面 / 人机三层收进一个入口。

三者消费同一套 Action / Observation（见 protocol.py），由 execute() 按动作类型路由：
- 人机原语（request_help / borrow_confirm / cooperate）→ human
- 界面动作按 meta.driver 路由：'desktop' → desktop，其余（默认）→ browser
"""
from __future__ import annotations

from protocol import Action, Observation
from drivers.browser import BrowserDriver
from drivers.desktop import DesktopDriver
from human import HumanInTheLoop
from control import ControlChannel

_HUMAN_TYPES = {"request_help", "borrow_confirm", "cooperate"}
# 浏览器变更型动作：人工接管时阻塞，交还后失效旧快照。
_MUTATING_BROWSER = {"navigate", "click", "fill", "press"}


class UnifiedRuntime:
    def __init__(self, work_dir: str, headless: bool = True, cdp_url: str | None = None):
        self.work_dir = work_dir
        # 浏览器惰性创建：纯桌面动作（meta.driver=desktop）不启动浏览器，
        # 也避免没有 Edge/Chrome 的机器上仅因桌面任务就失败。
        self._browser = None
        self._browser_kwargs = {"tmp_dir": f"{work_dir}/tmp",
                                "headless": headless, "cdp_url": cdp_url}
        self.desktop = DesktopDriver()
        self.control = ControlChannel(work_dir)
        self.human = HumanInTheLoop(work_dir, control=self.control)
        self._bsk = None

    @property
    def browser(self) -> BrowserDriver:
        if self._browser is None:
            self._browser = BrowserDriver(**self._browser_kwargs)
        return self._browser

    def _bsk_driver(self):
        if self._bsk is None:
            from drivers.bsk import BskDriver
            # 窗口策略由 UUC_BSK_WINDOW_MODE 控制：borrow/auto 优先借用用户标签页，
            # own 只用自有 Agent Window（详见 references/window-modes.md）。
            self._bsk = BskDriver(tmp_dir=f"{self.work_dir}/tmp")
        return self._bsk

    def attach_bsk_page(self, url: str, tab_id=None, prefer_borrow: bool | None = None) -> dict:
        """按窗口策略取得可操作页面；借用前先过人工授权门（borrow_confirm）。

        借用真实窗口/标签页是碰用户数据的高风险动作，必须先经 borrow_confirm
        人工 approve（fail-closed、可审计），不通过则降级自有窗口（不碰用户窗口）。
        """
        d = self._bsk_driver()
        want_borrow = (prefer_borrow if prefer_borrow is not None
                       else (d._window_mode in ("borrow", "auto")))
        if want_borrow:
            try:
                self.human.execute(Action(type="borrow_confirm", target=url))
            except (PermissionError, TimeoutError):
                # 授权被拒/超时：fail-closed，改走自有窗口，绝不静默借用。
                prefer_borrow = False
        return d.attach_page(url, tab_id=tab_id, prefer_borrow=prefer_borrow)

    def execute(self, a: Action) -> Observation:
        if a.type in _HUMAN_TYPES:
            return self.human.execute(a)
        driver = a.meta.get("driver")
        if driver == "desktop":
            return self.desktop.execute(a)
        if driver == "bsk":
            # bsk 借用用户窗口时同样受控制权约束：人工接管期间变更动作阻塞，
            # 交还后失效旧引用（迫使重新 snapshot），与 Playwright 后端一致。
            if a.type in _MUTATING_BROWSER:
                waited, _ = self.control.wait_agent(timeout=float(a.meta.get("control_timeout", 300)))
                if waited:
                    self._bsk_driver().invalidate_snapshot()
            return self._bsk_driver().execute(a)
        # 浏览器（Playwright 兜底）变更型动作前检查控制权：人工接管时阻塞；交还后失效旧快照。
        if a.type in _MUTATING_BROWSER:
            waited, _ = self.control.wait_agent(timeout=float(a.meta.get("control_timeout", 300)))
            if waited:
                self.browser.invalidate_snapshot()
        return self.browser.execute(a)

    def close(self):
        if self._browser is not None:
            self._browser.close()
        self.desktop.close()
        if self._bsk is not None:
            self._bsk.close()
