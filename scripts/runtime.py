"""统一运行时门面：把浏览器 / 桌面 / 人机三层收进一个入口。

三者消费同一套 Action / Observation（见 protocol.py），由 execute() 按动作类型路由：
- 人机原语（request_help / borrow_confirm / cooperate）→ human
- 界面动作按 meta.driver 路由：'desktop' → desktop，其余（默认）→ browser
"""
from __future__ import annotations

import os

from protocol import Action, Observation
from drivers.browser import BrowserDriver
from drivers.desktop import DesktopDriver
from drivers.guard import destructive_keyword
from human import HumanInTheLoop
from control import ControlChannel

_HUMAN_TYPES = {"request_help", "borrow_confirm", "cooperate"}
# 浏览器变更型动作：人工接管时阻塞，交还后失效旧快照。
_MUTATING_BROWSER = {"navigate", "click", "fill", "press"}


def _meta_seconds(meta: dict, key: str, default: float) -> float:
    """读取 meta 里的秒数：null/非数字回退默认，避免 float(None) 抛 TypeError。"""
    try:
        return float(meta.get(key, default))
    except (TypeError, ValueError):
        return float(default)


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
        # 借用用户标签页必须经过 borrow_confirm 人工门；通过后才置 True
        self._borrow_authorized = False
        # --cdp 接管已运行浏览器同样走 borrow_confirm 运行时强制门（fail-closed）
        self._cdp_url = cdp_url
        self._cdp_authorized = cdp_url is None

    def _authorize_cdp(self) -> None:
        """通过调试端口接管已运行浏览器前的运行时强制人工门。

        未经 borrow_confirm 批准（或拒绝/超时）一律不连接，抛 PermissionError。
        """
        try:
            self.human.execute(Action(
                type="borrow_confirm",
                target=f"cdp:{self._cdp_url}",
                value="通过调试端口(CDP)接管已运行的浏览器（含登录态与已打开标签页），请确认",
                meta={"timeout": 300},
            ))
        except Exception as e:  # noqa: BLE001 — 拒绝/超时/无人应答：fail-closed
            raise PermissionError(
                "borrow_confirm 未通过：未经人工确认不得通过调试端口接管已运行浏览器"
                f"（{type(e).__name__}: {e}）"
            ) from e
        self._cdp_authorized = True

    @property
    def browser(self) -> BrowserDriver:
        if self._browser is None:
            if self._cdp_url and not self._cdp_authorized:
                self._authorize_cdp()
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
        """按窗口策略取得可操作页面。

        借用用户标签页必须先通过运行时强制人工门 borrow_confirm（不依赖 agent 自觉调用）；
        未通过、被拒绝或超时一律不借用，降级自有 Agent Window（fail-closed）。
        """
        drv = self._bsk_driver()
        mode = getattr(drv, "_window_mode", "auto")
        wants_borrow = (mode in ("borrow", "auto")) if prefer_borrow is None else bool(prefer_borrow)
        already_borrowed = getattr(drv, "_borrowed_tab", None) is not None
        if wants_borrow and not already_borrowed:
            timeout = float(getattr(drv, "_borrow_timeout", 60.0) or 60.0)
            target = f"bsk-tab:{tab_id}" if tab_id is not None else "bsk-user-tab"
            try:
                self.human.execute(Action(
                    type="borrow_confirm", target=target, meta={"timeout": timeout}
                ))
            except Exception as e:  # noqa: BLE001 — 拒绝/超时/无人应答：fail-closed
                result = drv.attach_page(url, tab_id=tab_id, prefer_borrow=False)
                if isinstance(result, dict):
                    result = dict(result)
                    result["borrow_denied"] = f"{type(e).__name__}: {e}"
                    result.setdefault("reason", "borrow_confirm 未通过，已降级为自有窗口")
                return result
            self._borrow_authorized = True
        return drv.attach_page(url, tab_id=tab_id, prefer_borrow=prefer_borrow)

    def _raise_if_stopped(self) -> None:
        """人工 `ucu stop` 后拒绝所有新动作，直到 `ucu handoff --to agent` 交还。"""
        fn = getattr(getattr(self, "control", None), "stop_requested", None)
        if not callable(fn):
            return
        try:
            stopped = fn()
        except Exception:  # noqa: BLE001 — 状态读取失败不在此处拦截
            return
        if stopped is True:
            raise PermissionError(
                "人工已停止（ucu stop）：等人工 `ucu handoff --to agent` 交还后再继续"
            )

    def _driver_for_label(self, a: Action):
        driver = a.meta.get("driver")
        if driver == "desktop":
            return self.desktop
        if driver == "bsk":
            return self._bsk_driver()
        return self.browser

    def _confirm_destructive(self, a: Action, drv=None) -> None:
        """高危动作运行时强制人工门（借鉴 Skydive：不可逆动作前先复核/批准）。

        click 目标的可读名称命中高风险词时，动作不下发，先经 request_help 文件门
        等人工 `ucu answer --decision approve`；拒绝或超时 fail-closed。
        宿主机可用环境变量 UUC_DANGER_GATE=0 关闭这道门。
        """
        if os.environ.get("UUC_DANGER_GATE", "1").strip() == "0":
            return
        try:
            if drv is None:
                drv = self._driver_for_label(a)
            fn = getattr(drv, "label_of", None)
            label = fn(a.target) if callable(fn) else (a.target or "")
        except PermissionError:
            raise  # 例如 --cdp 接管被人工拒绝：原样上抛，不吞掉再重复弹门
        except Exception:  # noqa: BLE001 — 拿不到名称时交给后续派发报错
            label = a.target or ""
        if not isinstance(label, str):
            label = ""
        kw = destructive_keyword(label)
        if not kw:
            return
        # 与 human._timeout_seconds 一致：null/非数字回退默认，不因参数崩溃或误报 TypeError
        timeout = _meta_seconds(a.meta, "confirm_timeout", 300.0)
        try:
            self.human.execute(Action(
                type="request_help",
                target=label,
                value=(f"高危动作待人工批准：click「{label}」（命中高风险词「{kw}」）；"
                       f"批准后才真正执行"),
                meta={"timeout": timeout},
            ))
        except Exception as e:  # noqa: BLE001 — 拒绝/超时：fail-closed，不点击
            raise PermissionError(
                f"高危动作未获人工批准，已拒绝 click「{label}」：{type(e).__name__}: {e}"
            ) from e

    def execute(self, a: Action) -> Observation:
        if a.type in _HUMAN_TYPES:
            return self.human.execute(a)
        self._raise_if_stopped()
        driver = a.meta.get("driver")
        if driver == "desktop":
            self._confirm_destructive(a)
            return self.desktop.execute(a)
        if driver == "bsk":
            # 运行时强制拦截：当前持有借用标签页但未通过 borrow_confirm 授权时，一律拒绝
            drv = self._bsk_driver()
            if (getattr(drv, "_borrowed_tab", None) is not None
                    and not getattr(self, "_borrow_authorized", False)):
                raise PermissionError(
                    "borrow_confirm 未通过：未经人工确认不得操作已借用的用户标签页"
                )
            # bsk 借用用户窗口时同样受控制权约束：人工接管期间变更动作阻塞，
            # 交还后失效旧引用（迫使重新 snapshot），与 Playwright 后端一致。
            if a.type in _MUTATING_BROWSER:
                waited, _ = self.control.wait_agent(
                    timeout=_meta_seconds(a.meta, "control_timeout", 300.0))
                if waited:
                    drv.invalidate_snapshot()
            # 控制权/借用授权都通过后才做高危动作门：人工接管中不弹多余请求
            self._confirm_destructive(a, drv=drv)
            return drv.execute(a)
        # 浏览器（Playwright 兜底）变更型动作前检查控制权：人工接管时阻塞；交还后失效旧快照。
        if a.type in _MUTATING_BROWSER:
            waited, _ = self.control.wait_agent(
                timeout=_meta_seconds(a.meta, "control_timeout", 300.0))
            if waited:
                self.browser.invalidate_snapshot()
        # 通过 --cdp 接管外部浏览器：未经 borrow_confirm 授权不得派发任何动作
        if (getattr(self, "_cdp_url", None) and not getattr(self, "_cdp_authorized", False)
                and self._browser is not None):
            raise PermissionError(
                "borrow_confirm 未通过：未经人工确认不得操作通过调试端口接管的浏览器（CDP）"
            )
        self._confirm_destructive(a)
        return self.browser.execute(a)

    def close(self):
        if self._browser is not None:
            self._browser.close()
        self.desktop.close()
        if self._bsk is not None:
            self._bsk.close()
