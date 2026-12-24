"""BrowserSkill 后端：把统一协议动作委托给 bsk CLI（真实登录态浏览器）。

链路：open(建会话+导航+返回 context/observation) → 可选 cooperate sync(刷新上下文)
→ step/snapshot/read/… 带 --session --context（无目标动作再加 --observation）。
ref：`@eN` → bsk 的 `{"ref":"eN"}`；CSS → `{"selector":...}`。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

from protocol import Action, Observation, Ref

# 只匹配“行首（缩进后）即 @eN role "name"”的 VOM 引用行。页面正文若含
# `@e9 button "Fake"` 这类文本，不会被误解析成可点击引用（防伪引用注入）。
_VOM_REF_RE = re.compile(
    r"^[ \t]*@e(\d+)[ \t]+([A-Za-z][\w-]*)[ \t]*(?:\"((?:[^\"\\]|\\.)*)\")?",
    re.MULTILINE,
)

# bsk 只接受这些 URL 形态；提前拒绝可避免把 Intent WAL 弄成 UNKNOWN（冻结后续动作）。
_ALLOWED_URL_PREFIXES = ("http://", "https://", "file://")

# 导航护栏放在独立模块里，其他 agent 的实现可直接 import 复用同一名单。
from . import guard as _guard  # noqa: E402


def unsafe_navigation_reason(url: str) -> str | None:
    """返回拒绝原因；None 表示可以导航。仅判断导航目标，不判断请求。"""
    return _guard.refusal_reason(url)


class BskError(RuntimeError):
    """bsk 返回错误。"""


class UnsafeNavigationError(_guard.UnsafeNavigationError, BskError):
    """导航目标命中安全护栏；同时是 BskError，旧的 except 分支仍能捕获。"""


class BskBlockedError(BskError):
    """Intent WAL 存在未决副作用：bsk 会冻结该标签页的变更型动作。

    这不是普通失败——动作可能已经发生。禁止自动重放，必须先核对页面真实状态，
    再显式调用 `recover(confirm=True)`。
    """


class BskStaleRefError(BskError):
    """引用在本标签页已失效（导航、内容替换或人工操作导致）。"""


class BskObstructedError(BskError):
    """目标存在但被遮挡或不可用。bsk 拒绝派发，且**不会**冻结 WAL。

    处置：关闭遮罩/滚动到可见 → 重新 snapshot。不要调用 recover()。
    """


class BskControlError(BskError):
    """控制上下文失效（需 `cooperate sync` 重新取得），WAL 未冻结。

    处置：先 sync 再重试同一动作。不要调用 recover()。
    """


def find_bsk() -> str:
    p = os.environ.get("UUC_BSK_PATH") or shutil.which("bsk")
    if p:
        return p
    for cand in (r"D:\Agent\bsk\bsk.exe",):
        if os.path.isfile(cand):
            return cand
    raise FileNotFoundError("未找到 bsk，请设置 UUC_BSK_PATH 或安装 BrowserSkill")


class BskDriver:
    def __init__(self, tmp_dir: str | None = None, bsk_path: str | None = None,
                 window_mode: str | None = None):
        self._bsk = bsk_path or find_bsk()
        self._tmp_dir = tmp_dir or os.getcwd()
        self._session_id = None
        self._context_id = None
        self._observation_id = None
        self._control_policy = None
        self._refs: list[tuple[str, str, str]] = []  # [(ref, role, name), ...] 树序
        # 历史 ref→(role,name)：跨快照重锚用。引用会随观察轮换，身份不会。
        self._ref_identities: dict[str, tuple[str, str]] = {}
        # 窗口策略：bsk 的一个会话 = 一个 Agent Window。close 只交还标签、不关窗口，
        # 所以默认在退出时关掉本会话自己开出来的标签，让窗口随最后一个标签一起消失。
        self._keep_window = os.environ.get("UUC_BSK_KEEP_WINDOW") == "1"
        # 默认不写死 scope：bsk 会按调用方环境派生稳定 scope（同一 harness 内一致）。
        # 固定成某个名字有风险——一旦该 scope 绑定的会话卡死，坏状态会被长期固化。
        self._scope = os.environ.get("UUC_BSK_SCOPE") or None
        # 页面归属模式：
        #   "borrow" —— 优先借用用户已打开的标签页（在你的窗口/登录态里干活），失败自动降级；
        #   "own"    —— 只用会话自己的 Agent Window（现状）；
        #   "auto"   —— 有可借标签就借，否则自开（默认）。
        self._window_mode = (window_mode or os.environ.get("UUC_BSK_WINDOW_MODE") or "auto").lower()
        self._borrowed_tab: int | None = None
        self._primary_tab: int | None = None
        self._borrow_timeout = float(os.environ.get("UUC_BSK_BORROW_TIMEOUT", "60"))
        # 保持会话常驻（默认开）：不调用 bsk close，Agent Window 不随会话结束消失，
        # 后续进程（同 scope）复用它，表现为"只多标签页、不反复开窗"。
        # 需要每次独立窗口时设 UUC_BSK_KEEP_SESSION=0。
        self._keep_session = os.environ.get("UUC_BSK_KEEP_SESSION", "1") != "0"
        # 可选快通道：截图走 CDP（约 110–154 ms）而不用扩展捕获（约 273 ms）。
        # 仅当设置了 UUC_CDP_URL 或 UUC_FAST_SHOT=1 时启用；连接失败即在本会话内停用。
        self._page_url: str | None = None
        self._fast_shot = None
        self._fast_shot_disabled = False
        self._fast_shot_error: str | None = None

    # ---- 借用租约（默认模式）----
    def find_user_tabs(self, url_part: str | None = None) -> list[dict]:
        """会话可见的用户标签页；可按 URL 片段过滤。"""
        tabs = [t for t in self.list_tabs() if t.get("scope") == "user"]
        if url_part:
            tabs = [t for t in tabs if url_part in (t.get("url") or "")]
        return tabs

    def _sole_session(self) -> str | None:
        """daemon 里唯一的活跃会话 id（常驻模式下接管前一个进程留下的会话）。"""
        p = subprocess.run([self._bsk, "session", "list", "--json"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30)
        try:
            data = json.loads(p.stdout or "[]")
        except json.JSONDecodeError:
            return None
        ids = [s.get("session_id") for s in data if isinstance(s, dict) and s.get("session_id")]
        return ids[0] if len(ids) == 1 else None

    def _ensure_session(self) -> str | None:
        """确保存在会话（借用标签页的前提）。"""
        if self._session_id:
            return self._session_id
        args = ["session", "start", "--no-focus"]
        if self._scope:
            args += ["--scope", self._scope]
        out = self._run(args, timeout=120)
        self._session_id = (out.get("session_id")
                            or (out.get("session") or {}).get("session_id"))
        return self._session_id

    def attach_page(self, url: str, tab_id: int | str | None = None,
                    prefer_borrow: bool | None = None) -> dict:
        """按窗口策略取得一个可操作的页面，返回 {"mode", "tab_id", "reason"}。

        借用语义：把用户标签**移入**会话的 Agent Window，在它上面操作，结束时 `release_page()`
        归还。借用失败（未确认/超时/不可借）属 effect_state=none，自动降级为自有窗口，
        不会重复业务动作。
        """
        want_borrow = (self._window_mode in ("borrow", "auto") if prefer_borrow is None
                       else prefer_borrow)
        fail_reason = ""
        if want_borrow and self._borrowed_tab is None:
            self._ensure_session()
            cand = tab_id or next((t.get("tab_id") for t in self.find_user_tabs(url)), None)
            if cand:
                try:
                    # 让 bsk 自己计时确认窗口，客户端超时留足余量，避免杀进程留下服务端等待
                    secs = int(self._borrow_timeout)
                    self.borrow(cand, timeout=secs + 30, confirm_timeout=f"{secs}s")
                    self._borrowed_tab = int(cand)
                except (BskError, subprocess.TimeoutExpired) as e:
                    # borrow 本身失败（未确认/超时/拒绝）：标签未借走，降级自有窗口。
                    first = str(e).splitlines()[0]
                    if ("can display the borrow confirmation" in first
                            or "confirmation_ui_unavailable" in first):
                        # 确认 UI 需要一个可注入的活跃用户标签：内部页（edge://、扩展页）
                        # 无法承载；目标标签在后台时也可能失败。
                        fail_reason = ("没有用户标签能显示借用确认：请把要借的网页标签切到前台"
                                       "（edge://、chrome-extension:// 等内部页无法承载确认弹窗）")
                    elif "confirm" in first or "timeout" in first.lower():
                        fail_reason = "借用未确认（超时/拒绝），已降级为自有窗口"
                    else:
                        fail_reason = f"借用失败：{first[:70]}"
                else:
                    # borrow 成功：标签已借走。后续 select/snapshot 失败必须归还，
                    # 否则会出现「标签被借走却报告自有窗口」的状态不一致。
                    try:
                        self.select_tab(cand)
                        obs = self.execute(Action(type="snapshot"))
                    except (BskError, subprocess.TimeoutExpired) as e:
                        self.release_page()
                        fail_reason = (f"借用成功但快照失败，已归还标签："
                                       f"{str(e).splitlines()[0][:70]}")
                    else:
                        return {"mode": "borrow", "tab_id": int(cand),
                                "reason": "用户已确认借用", "count": len(obs.refs)}
            else:
                fail_reason = "没有匹配的用户标签页，使用自有窗口"

        obs = self.execute(Action(type="navigate", target=url))
        return {"mode": "own", "tab_id": self._primary_tab,
                "reason": fail_reason or "自有 Agent Window", "count": len(obs.refs)}
    def release_page(self) -> dict:
        """归还借来的标签页；幂等，退出/异常路径都要调用。"""
        if self._borrowed_tab is None:
            return {"returned": False, "reason": "没有借用的标签页"}
        tid = self._borrowed_tab
        self._borrowed_tab = None
        try:
            self._run(["tab", "return", str(tid), *self._session_only_args()], timeout=60)
            return {"returned": True, "tab_id": tid}
        except BskError as e:
            return {"returned": False, "tab_id": tid,
                    "reason": str(e).splitlines()[0][:120]}

    # ---- 标签页 / 窗口 ----
    def list_tabs(self) -> list[dict]:
        return self._run(["tab", "list", *self._session_only_args()]).get("tabs") or []

    def new_tab(self, url: str, background: bool = False) -> int | None:
        """在**当前会话的 Agent Window 内**新建标签页（不开新窗口）。

        bsk 的 URL 通过 `--url` 传入；`--no-active` 可在后台打开。
        """
        args = ["tab", "create", "--url", url, *self._session_only_args()]
        if background:
            args.append("--no-active")
        out = self._run(args, timeout=90)
        tab = (out.get("tab") or {})
        return tab.get("tab_id") or out.get("tab_id")

    def select_tab(self, tab_id: int | str) -> dict:
        return self._run(["tab", "select", str(tab_id), *self._session_only_args()])

    def borrow(self, tab_id: int | str, timeout: float = 120,
               confirm_timeout: str | None = None) -> dict:
        """把用户已打开的标签页借入会话（需用户在浏览器点确认）。

        `confirm_timeout` 传给 bsk（如 "45s"）：确认等待由 bsk 计时并干净返回
        `confirmation_timeout`（effect_state=none）。而客户端 subprocess 超时必须
        **大于**它，否则会杀掉客户端却留下服务端仍在等待的命令，把会话卡死。
        """
        args = ["tab", "borrow", str(tab_id), *self._session_only_args()]
        if confirm_timeout:
            args += ["--timeout", confirm_timeout]
        return self._run(args, timeout=timeout)

    def _close_own_tabs(self) -> int:
        """关掉本会话自己开出的标签页，返回关闭数量；借来的用户标签不动。"""
        closed = 0
        try:
            for t in self.list_tabs():
                if t.get("scope") != "agent":
                    continue
                try:
                    self._run(["tab", "close", str(t.get("tab_id")),
                               *self._session_only_args()], timeout=30)
                    closed += 1
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        return closed

    def _identity_of(self, ref: str) -> tuple[str, str] | None:
        """旧 ref 的语义身份 (role, name)，用于重新观察后重锚。"""
        if ref in self._ref_identities:
            return self._ref_identities[ref]
        for r, role, name in self._refs:
            if r == ref:
                return (role, name)
        return None

    def label_of(self, target: str | None) -> str:
        """目标的可读名称（供运行时高危动作门判定）。"""
        if not target:
            return ""
        if target.startswith("@e"):
            ident = self._identity_of(target[1:])
            return ident[1] if ident else ""
        return target

    def _reanchor_params(self, params_json: str) -> str | None:
        """重新观察后，把 params 里的旧 ref 换成同名同角色的新 ref。

        只在语义身份唯一时替换；多义则不猜，返回 None 让调用方按失败处理。
        """
        try:
            params = json.loads(params_json)
        except (TypeError, json.JSONDecodeError):
            return None
        old = params.get("ref")
        if not old:
            return None
        ident = self._identity_of(str(old))
        if ident is None:
            return None
        self._absorb(self._run(["snapshot", *self._session_only_args()], timeout=90))
        matches = [r for r, role, name in self._refs if (role, name) == ident]
        if len(matches) != 1:
            return None
        params["ref"] = matches[0]
        return json.dumps(params)

    # ---- bsk 调用 ----
    def _run(self, args: list[str], timeout: float = 60, json_flag: bool = True,
             _retry: bool = True) -> dict:
        cmd = [self._bsk, *args] + (["--json"] if json_flag else [])
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        try:
            out = json.loads(p.stdout or "{}")
        except json.JSONDecodeError:
            out = {"_raw": p.stdout, "_stderr": p.stderr}
        if p.returncode != 0 or out.get("ok") is False:
            # 便于定位：bsk 静默退出时也能看到是哪条命令
            out.setdefault("_cmd", " ".join(cmd[:8]))
            # 会话已被外部结束（close --all、daemon 重启等）：清掉本地残留，
            # 否则后续每个调用都会拿着死会话报错。
            _msg = json.dumps(out, ensure_ascii=False)
            if "has ended" in _msg or "unknown session" in _msg.lower():
                self._session_id = None
                self._context_id = None
                self._observation_id = None
                self._refs = []
                # 会话被外部结束（bsk close 会归还借用标签），本地借用状态一并清空，
                # 否则下次 attach_page 会误以为仍在借用而跳过 borrow。
                self._borrowed_tab = None
            # 原生对话框挂起不是失败：动作在等 dialog 决定，重复派发会重复业务动作。
            # 注意 code 可能嵌在 action.error 里，顶层未必有。
            code = (out.get("code")
                    or ((out.get("action") or {}).get("error") or {}).get("code")
                    or (out.get("error") or {}).get("code"))
            if code == "dialog_pending":
                out["_dialog_pending"] = True
                return out
            try:
                self._raise_error(out, p)
            except BskControlError as e:
                # 控制上下文失效且确认未派发输入（effect_state=none）时，自动 sync 后重试一次。
                # 这不是“重放”：什么都没发出去，重新取得上下文后执行的是首次派发。
                if (_retry and self._session_id and args and args[0] != "cooperate"
                        and getattr(e, "effect_state", "?") == "none"):
                    self._sync()
                    # 必须用新上下文重写 argv：直接复用旧 argv 会把失效的 --context 再发一次。
                    # 只替换已存在的标志，不新增——`evaluate --unverified` 与 `--observation` 互斥。
                    retry_args = list(args)
                    for flag, val in (("--context", self._context_id),
                                      ("--observation", self._observation_id)):
                        if val and flag in retry_args:
                            retry_args[retry_args.index(flag) + 1] = val
                    return self._run(retry_args, timeout, json_flag, _retry=False)
                raise
            except BskError as e:
                # 目标在观察与派发之间位移：确认未派发输入时，重新观察并按 role+name 重锚一次。
                if (_retry and self._session_id and args
                        and "moved or disappeared" in str(e)
                        and getattr(e, "effect_state", "?") == "none"
                        and "--params" in args):
                    i = args.index("--params")
                    new_params = self._reanchor_params(args[i + 1])
                    if new_params:
                        retry_args = list(args)
                        retry_args[i + 1] = new_params
                        for flag, val in (("--context", self._context_id),
                                          ("--observation", self._observation_id)):
                            if val and flag in retry_args:
                                retry_args[retry_args.index(flag) + 1] = val
                        return self._run(retry_args, timeout, json_flag, _retry=False)
                raise
        return out

    @staticmethod
    def _raise_error(out: dict, p) -> None:
        """把 bsk 的失败翻译成带恢复动作的异常，区分“可重试”与“禁止重放”。

        bsk 的失败有两种外形：顶层 {code,message,data}（如 open/cooperate），
        和 step 的嵌套 {action:{error:{code,message,data}}}。两者都要取到
        `effect_state`——`none` 表示什么都没发出去（可安全重新观察后再试），
        `unknown` 表示可能已生效（必须核对，禁止重放）。
        """
        err = out
        action = out.get("action")
        if isinstance(action, dict) and isinstance(action.get("error"), dict):
            err = action["error"]
        msg = (err.get("message") or err.get("hint") or "")
        if not msg:
            msg = str(out.get("message") or out.get("_raw") or (p.stderr or "")).strip()
        msg = str(msg)[:600] or f"bsk 失败且未提供错误信息（rc={p.returncode}，命令：{out.get('_cmd', '?')}）"
        data = err.get("data") or out.get("data") or {}
        effect = data.get("effect_state") or "?"
        # 无输出退出：bsk 没告诉我们动作是否已生效，按“未知”处理，禁止重放
        if "未提供错误信息" in msg:
            effect = "unknown"
        code = str(err.get("code") or out.get("code") or p.returncode)
        reason = data.get("reason") or ""
        recovery = data.get("recovery") or ""
        ctx = f"（code={code}, phase={data.get('phase')}, effect_state={effect}"
        ctx += f", reason={reason}）" if reason else "）"

        # 未决副作用：bsk 冻结该标签页，任何重放都可能重复业务动作。
        # 判据必须收紧到 WAL 语义本身——bsk 也用 permission_denied 表示
        # 遮挡、控制上下文失效等“什么都没发出去”的拒绝，那些场景 ledger 并未冻结。
        if ("uncertain side effect" in msg or "mutating action blocked" in msg
                or "ledger" in msg.lower()):
            exc = BskBlockedError(
                f"bsk 已冻结该标签页（Intent WAL 存在未决副作用）：{msg}\n"
                f"恢复：先核对页面真实状态，再调用 driver.recover(confirm=True)；"
                f"或手工 `bsk ledger status` / `bsk ledger resolve`。禁止直接重放原动作。"
            )
            exc.effect_state = effect
            raise exc
        if "covered or unavailable" in msg or "is covered" in msg:
            exc = BskObstructedError(
                f"目标被遮挡或不可用，未派发输入：{msg}{ctx}。"
                f"处置：关闭遮罩/滚动到可见后重新 snapshot；WAL 未冻结，无需 recover()。"
            )
            exc.effect_state = effect
            raise exc
        if "control context" in msg or "cooperate sync" in msg:
            exc = BskControlError(
                f"控制上下文失效：{msg}{ctx}。"
                f"处置：先 cooperate sync 再重试同一动作；WAL 未冻结，无需 recover()。"
            )
            exc.effect_state = effect
            raise exc
        if re.search(r"\bref\b[^.]{0,40}\bunknown\b", msg, re.I) or "unknown for tab" in msg.lower():
            raise BskStaleRefError(
                f"引用已失效：{msg}{ctx}。导航、内容替换或人工操作都会使旧 @eN 失效，请重新 snapshot。"
            )
        if code == "no_browser_connected":
            raise BskError(
                "bsk daemon 已运行但没有浏览器连上来：请打开 Chrome/Edge 的 BrowserSkill 扩展，"
                "确认状态为已连接，且与本机 daemon 的 ws://127.0.0.1:52800 一致。"
                "（`bsk status` 中 browsers connected 应为 ≥1）"
            )
        hint = f" 建议：{recovery}" if recovery else ""
        raise BskError(f"bsk 错误：{msg}{ctx}{hint}")

    def _session_args(self) -> list[str]:
        args = []
        if self._session_id:
            args += ["--session", self._session_id]
        if self._context_id:
            args += ["--context", self._context_id]
        return args

    def _session_only_args(self) -> list[str]:
        return ["--session", self._session_id] if self._session_id else []

    def _parse_refs(self, text: str) -> list[tuple[str, str, str]]:
        return [(f"e{m.group(1)}", m.group(2), m.group(3) or "")
                for m in _VOM_REF_RE.finditer(text)]

    def _absorb(self, out: dict) -> str:
        """吸收 bsk 输出里的会话/上下文/观察与 refs，返回观察文本。"""
        if "session_id" in out:
            self._session_id = out["session_id"]
        if "context_id" in out:
            self._context_id = out["context_id"]
        if "observation_id" in out:
            self._observation_id = out["observation_id"]
        post = out.get("post") or {}
        if "context_id" in post:
            self._context_id = post["context_id"]
        pobs = post.get("observation") or {}
        if "observation_id" in pobs:
            self._observation_id = pobs["observation_id"]
        obs = out.get("observation") or {}
        if "observation_id" in obs:
            self._observation_id = obs["observation_id"]
        text = obs.get("text") or pobs.get("text") or out.get("vom") or out.get("text") or ""
        self._refs = self._parse_refs(text)
        for r, role, name in self._refs:
            self._ref_identities[r] = (role, name)
        return text

    def _sync(self) -> None:
        if not self._session_id:
            return
        # 必须带 --json：否则拿不到新的 context_id/observation_id，
        # “同步过”却仍用过期观察，后续动作会报 observation_changed。
        out = self._run(["cooperate", "sync", "--session", self._session_id], json_flag=True)
        self._absorb(out)
        self._context_id = out.get("context_id") or self._context_id
        obs = out.get("observation") or (out.get("post") or {}).get("observation") or {}
        self._observation_id = (out.get("observation_id")
                                or obs.get("observation_id")
                                or self._observation_id)
        self._control_policy = out.get("control_policy") or self._control_policy

    def _refs_obs(self) -> list[Ref]:
        return [Ref(id=f"@{ref}", kind=role, name=name, extra={"bsk_ref": ref})
                for ref, role, name in self._refs]

    def invalidate_snapshot(self) -> None:
        """人工接管期间失效旧引用：交还后 agent 必须重新 snapshot。

        与 Playwright 后端的 invalidate_snapshot 语义对齐：清空缓存引用，
        使后续 @eN 动作报「重新 snapshot」，绝不带着过期引用继续点。
        """
        self._refs = []
        self._ref_identities = {}

    def _target_ref(self, target: str) -> dict:
        """@eN → {'ref': 'eN'}；否则当作 CSS 选择器 → {'selector': target}。"""
        if target.startswith("@e"):
            ref = f"e{target[2:]}"
            if ref not in {r for r, _, _ in self._refs}:
                raise ValueError(f"引用 {target} 已失效或不存在，请重新 snapshot")
            return {"ref": ref}
        return {"selector": target}

    # ---- 动作 ----
    def _navigate(self, a: Action) -> Observation:
        url = (a.target or "").strip()
        if not url.lower().startswith(_ALLOWED_URL_PREFIXES):
            raise ValueError(
                f"不支持的 URL: {url!r}；bsk 只接受 http:// https:// file:// 开头。"
                f"提前拒绝可避免把 Intent WAL 弄成 UNKNOWN 而冻结后续动作。"
            )
        refuse = unsafe_navigation_reason(url)
        if refuse:
            raise UnsafeNavigationError(refuse)
        # 先 open：新建会话时不需要观察；复用已有会话时 bsk 会报
        # observation_required，此时再接管会话、sync 出观察后重试。
        base_args = ["open", url, *(["--scope", self._scope] if self._scope else []),
                     *(["--observation", self._observation_id]
                       if self._observation_id else [])]
        try:
            out = self._run([*base_args, *self._session_only_args()], timeout=120)
        except BskError as e:
            msg = str(e)
            if "observation_required" in msg or "frame changed" in msg:
                if not self._session_id:
                    sid = self._sole_session()
                    if sid:
                        self._session_id = sid
                if self._session_id:
                    self._sync()
                    out = self._run([*base_args, *self._session_only_args(),
                                     *(["--observation", self._observation_id]
                                       if self._observation_id else [])], timeout=120)
                else:
                    raise
            else:
                raise
        text = self._absorb(out)
        self._primary_tab = out.get("tab_id") or self._primary_tab
        self._page_url = out.get("url") or url
        # open 已返回 target-policy context；同步一次确立基线（处理"人先导航"等情况）
        self._sync()
        # 真正的观察以 snapshot 为准：open/sync 的返回在不同策略下可能不含 VOM
        try:
            snap_text = self._absorb(self._run(["snapshot", *self._session_only_args()],
                                               timeout=90))
            if snap_text.strip():
                text = snap_text
        except BskError:
            pass
        return Observation(kind="snapshot", text=text, refs=self._refs_obs(),
                           meta={"count": len(self._refs), "ref_scope": "snapshot",
                                 "control_policy": self._control_policy,
                                 "url": out.get("url", "")})

    def _snapshot(self, a: Action) -> Observation:
        out = self._run(["snapshot", *self._session_only_args()])
        text = self._absorb(out)
        return Observation(kind="snapshot", text=text, refs=self._refs_obs(),
                           meta={"count": len(self._refs), "ref_scope": "snapshot"})

    def _observe(self, a: Action) -> Observation:
        out = self._run(["observe", *self._session_only_args()])
        text = self._absorb(out)
        return Observation(kind="snapshot", text=text, refs=self._refs_obs(),
                           meta={"count": len(self._refs), "ref_scope": "snapshot",
                                 "observation_source": "vom"})

    def _step(self, a: Action, action: str, params: dict, targeted: bool = True) -> Observation:
        args = ["step", *self._session_args()]
        if not targeted and self._observation_id:
            args += ["--observation", self._observation_id]
        args += ["--action", action, "--params", json.dumps(params)]
        try:
            out = self._run(args)
        except BskError as e:
            # 表单提交/跳转瞬间 bsk 可能无输出退出：动作是否生效未知。
            # 不重放，改为立刻观察核实；能观察到页面即认为动作已生效。
            if "未提供错误信息" in str(e):
                try:
                    snap = self._run(["snapshot", *self._session_only_args()], timeout=90)
                except BskError:
                    raise e from None
                text = self._absorb(snap)
                return Observation(kind="snapshot", text=text[:2000], refs=self._refs_obs(),
                                   meta={"action": action, "effect_verified": "snapshot_after_uncertain"})
            raise
        text = self._absorb(out)
        return Observation(kind="text", text=text[:2000], meta={"action": action})

    def _click(self, a: Action) -> Observation:
        return self._step(a, "click", self._target_ref(a.target))

    def _fill(self, a: Action) -> Observation:
        return self._step(a, "fill", {**self._target_ref(a.target), "value": a.value})

    def _press(self, a: Action) -> Observation:
        # 有目标(如 @eN)则 targeted；否则为无目标按键，附加 --observation
        if a.target and a.target.startswith("@e"):
            return self._step(a, "press", {**self._target_ref(a.target), "key": a.value})
        return self._step(a, "press", {"key": a.value}, targeted=False)

    def _read(self, a: Action) -> Observation:
        args = ["read", *self._session_args()]
        if a.target and a.target.startswith("@e"):
            args += ["--ref", f"e{a.target[2:]}"]
        elif a.target:
            args += ["--selector", a.target]
        out = self._run(args)
        return Observation(kind="text",
                           text=json.dumps(out.get("result", out), ensure_ascii=False)[:2000])

    def _screenshot(self, a: Action) -> Observation:
        path = a.artifact or os.path.join(self._tmp_dir, "bsk-shot.png")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        if self._try_fast_shot(path):
            return Observation(kind="screenshot", artifact=path,
                               meta={"backend": "cdp", "fast_path": True})
        self._run(["screenshot", *self._session_only_args(), "--out", path])
        return Observation(kind="screenshot", artifact=path,
                           meta={"backend": "bsk", "fast_path": False})

    def _try_fast_shot(self, path: str) -> bool:
        """尝试 CDP 快通道截图。找不到端点、失败或不可用均返回 False 由调用方回退。"""
        if self._fast_shot_disabled:
            return False
        try:
            from .fast_shot import FastShot, resolve_cdp_url
        except ImportError:
            from drivers.fast_shot import FastShot, resolve_cdp_url  # type: ignore
        if self._fast_shot is None:
            cdp = resolve_cdp_url()
            if not cdp:
                return False
            self._fast_shot = FastShot(cdp)
        try:
            if self._fast_shot.capture(self._page_url, path):
                return True
            self._fast_shot_error = self._fast_shot.last_error
        except Exception as e:  # noqa: BLE001
            self._fast_shot_error = str(e)
        # _page_url 只在 navigate 更新；click/fill/press 触发的跳转会让它过期，
        # 使 CDP 按旧 URL 匹配失败。连接仍在时刷新活跃标签页 URL 重试一次。
        if self._fast_shot.connected:
            try:
                fresh = self._active_tab_url()
                if fresh and fresh != self._page_url:
                    self._page_url = fresh
                    if self._fast_shot.capture(fresh, path):
                        return True
            except Exception:  # noqa: BLE001
                pass
        # 只有「从未成功连接过」才停用：反复试只会反复超时。
        # 找不到标签页、截图超时等业务失败时连接仍在；曾连上后断开则下次重连。
        # 常驻 daemon 下尤其不能因为一次页面没匹配就永久关掉快通道。
        fs = self._fast_shot
        if not fs.connected and not fs.ever_connected:
            self._fast_shot_disabled = True
        return False

    def _active_tab_url(self) -> str | None:
        """从 bsk 获取当前会话活跃标签页的 URL，用于刷新过期的 _page_url。"""
        try:
            tabs = self.list_tabs()
        except Exception:  # noqa: BLE001
            return None
        active = next((t for t in tabs if t.get("active")), None)
        if active is None and tabs:
            active = tabs[0]
        return (active or {}).get("url")

    def _evaluate(self, a: Action) -> Observation:
        out = self._run(["evaluate", *self._session_args(), a.value, "--unverified"])
        return Observation(kind="text", text=json.dumps(out, ensure_ascii=False)[:2000])

    def execute(self, a: Action) -> Observation:
        handlers = {
            "navigate": self._navigate,
            "click": self._click,
            "fill": self._fill,
            "read": self._read,
            "press": self._press,
            "screenshot": self._screenshot,
            "snapshot": self._snapshot,
            "observe": self._observe,
            "evaluate": self._evaluate,
        }
        fn = handlers.get(a.type)
        if fn is None:
            raise ValueError(f"bsk driver 不支持动作: {a.type}")
        return fn(a)

    def ledger_status(self) -> dict:
        """读取 Intent WAL 状态：frozen=True 表示该标签页的变更型动作被封锁。"""
        try:
            return self._run(["ledger", "status", *self._session_only_args()])
        except BskError:
            # 会话失效后按全局查；仍失败就如实抛出
            self._session_id = None
            self._context_id = None
            self._observation_id = None
            return self._run(["ledger", "status"])

    # ---- 原生对话框（12 类动作无法表达，属驱动级扩展）----
    def dialog_status(self) -> dict:
        """查询挂起的原生对话框（alert/confirm/prompt/beforeunload）。"""
        return self._run(["dialog", "status"])

    def dialog_accept(self, dialog_id: str) -> dict:
        """接受对话框：`bsk dialog accept` 必须显式传对话框 ID。"""
        return self._run(["dialog", "accept", dialog_id, *self._session_only_args()])

    def dialog_dismiss(self, dialog_id: str) -> dict:
        return self._run(["dialog", "dismiss", dialog_id, *self._session_only_args()])

    def recover(self, confirm: bool = False) -> dict:
        """从“未决副作用”状态恢复。

        `confirm=False`（默认）只报告状态，不做任何调和——因为 UNKNOWN 意味着
        动作可能已经真实发生，盲目调和会把“未知”当成“未发生”。
        只有在核对过页面/业务状态、确认可以结案后，才传 `confirm=True`。
        """
        status = self.ledger_status()
        pending = status.get("pending_unknown") or []
        if not status.get("frozen") and not pending:
            return {"frozen": False, "pending_unknown": 0, "reconciled": False,
                    "note": "Intent WAL 无未决项"}
        if not confirm:
            return {"frozen": bool(status.get("frozen")), "pending_unknown": len(pending),
                    "reconciled": False, "needs_verification": True,
                    "pending": [{"operation_id": p.get("operation_id"),
                                 "method": p.get("method"),
                                 "target": p.get("target_summary")} for p in pending],
                    "note": "存在未决副作用；先核对页面真实状态，再调用 recover(confirm=True)"}
        resolved = []
        for p in pending:
            args = ["ledger", "resolve"]
            if p.get("session_id"):
                args += ["--session", p["session_id"]]
            if p.get("operation_id"):
                args += ["--operation-id", p["operation_id"]]
            self._run(args)
            resolved.append(p.get("operation_id"))
        after = self.ledger_status()
        # 结案后旧上下文与旧会话都不可信：清空它们，下一次 navigate 会开新会话。
        # 复用已死会话正是“recover 后又报 control context 失效”的来源。
        self._context_id = None
        self._observation_id = None
        self._session_id = None
        self._refs = []
        return {"frozen": bool(after.get("frozen")),
                "pending_unknown": len(after.get("pending_unknown") or []),
                "reconciled": True, "resolved": resolved}

    def close(self):
        """结束会话。先把借来的标签页归还原窗口，再关掉自己开出的标签页，
        使 Agent Window 随最后一个标签消失（`UUC_BSK_KEEP_WINDOW=1` 则保留窗口）。

        注意：常驻模式（`UUC_BSK_KEEP_SESSION`，默认开启）下本方法**不结束会话**，
        只清空上下文，会话与窗口留给同 scope 的下一次调用复用。基准脚本、一次性任务
        等需要真正释放会话的调用方，应在 close() 前设 `self._keep_session = False`。
        """
        # 释放快通道：其线程池是非 daemon 线程、Playwright driver 是外部 node 进程，
        # 不显式关闭会泄漏。放在所有早退路径之前。
        if self._fast_shot is not None:
            try:
                self._fast_shot.close()
            finally:
                self._fast_shot = None
        if not self._session_id:
            return
        # 归还优先级最高：即使后面清理失败，用户标签也要回到原窗口
        self.release_page()
        if self._keep_session:
            # 常驻模式：只丢掉上下文，保留会话与窗口，下次（同 scope）直接复用
            self._context_id = None
            self._observation_id = None
            self._refs = []
            return
        if not self._keep_window:
            self._close_own_tabs()
        try:
            self._run(["close", self._session_id], timeout=30)
        except Exception:
            pass
        self._session_id = None
