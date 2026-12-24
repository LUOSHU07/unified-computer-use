"""浏览器驱动：Playwright 后端，复用本机 Edge / Chrome（自动探测）。

定位寻址：@eN 引用 / CSS 选择器 / role= 语义定位器。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys

from playwright.sync_api import sync_playwright

from drivers.guard import StaleSnapshotError, assert_safe
from protocol import Action, Observation, Ref

_SELECTOR = 'a,button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],[role="checkbox"]'
_ROLE_TARGET = re.compile(r"^role=([a-zA-Z0-9_-]+)(?:\s+name=(.+))?$")

# 结构化观察的"充分性"探针：单次 JS 计算，避免为决策付出快照枚举成本。
_STRUCTURED_STATS_JS = """(selector) => {
    const interactives = Array.from(document.querySelectorAll(selector)).filter(e => {
        const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden';
    });
    const canvases = Array.from(document.querySelectorAll('canvas')).filter(c => {
        const cs = getComputedStyle(c);
        return cs.display !== 'none' && cs.visibility !== 'hidden';
    });
    let canvasArea = 0;
    for (const c of canvases) {
        const r = c.getBoundingClientRect();
        canvasArea += Math.max(0, r.width) * Math.max(0, r.height);
    }
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    return {
        visible_interactives: interactives.length,
        canvas_count: canvases.length,
        canvas_area_ratio: canvasArea / Math.max(1, vw * vh),
        body_text_length: (document.body ? document.body.innerText : '').trim().length,
    };
}"""

# aria_snapshot(mode='ai') 的 YAML 解析：从 `- role "name" [ref=eN]` 行提取 (ref, role, name)。
_ARIA_REF_RE = re.compile(r"\[ref=([^\]]+)\]")
_ARIA_ROLE_RE = re.compile(r"^\s*-\s+([a-zA-Z][\w-]*)")
_ARIA_NAME_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')

# 可动作的 ARIA 角色（等价于旧 CSS 选择器覆盖的表单控件/链接/按钮，按无障碍语义归一）。
_ACTIONABLE_ROLES = {
    "button", "link", "textbox", "searchbox", "checkbox", "radio",
    "combobox", "listbox", "option", "switch", "slider", "spinbutton",
    "tab", "menuitem", "menuitemcheckbox", "menuitemradio",
}

_CANDIDATE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

_MAC_CANDIDATE_PATHS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    os.path.expanduser("~/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
]

_UNIX_BROWSER_BINARIES = [
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    "microsoft-edge", "microsoft-edge-stable", "brave-browser",
]


def find_browser() -> str:
    """探测 Edge/Chrome 可执行文件。顺序：环境变量 → 平台常见路径/PATH → 注册表（Windows）。"""
    # 1. 环境变量（各平台通用）
    for var in ("UUC_BROWSER_PATH", "EDGE_PATH", "CHROME_PATH"):
        p = os.environ.get(var)
        if p and os.path.isfile(p):
            return p
    # 2. 平台常见安装路径
    candidates = list(_CANDIDATE_PATHS)  # 局部复制，避免每次调用污染模块级列表
    if sys.platform == "darwin":
        candidates = list(_MAC_CANDIDATE_PATHS)
    elif sys.platform.startswith("linux"):
        candidates = []
    if sys.platform != "win32":
        for name in _UNIX_BROWSER_BINARIES:
            found = shutil.which(name)
            if found:
                return found
    elif os.environ.get("USERNAME"):
        candidates.append(
            rf"C:\Users\{os.environ['USERNAME']}\AppData\Local\Google\Chrome\Application\chrome.exe"
        )
    for p in candidates:
        if os.path.isfile(p):
            return p
    # 3. Windows 注册表（仅 Windows）
    if sys.platform == "win32":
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
    raise FileNotFoundError(
        "未找到 Edge/Chrome，请设置环境变量 UUC_BROWSER_PATH 指向浏览器可执行文件，"
        "或执行 `python -m playwright install chromium` 安装 Playwright 自带内核"
    )


def find_bundled_chromium() -> str | None:
    """返回 Playwright 自带 Chromium 的可执行文件路径；未安装返回 None。"""
    try:
        pw = sync_playwright().start()
        try:
            path = pw.chromium.executable_path
        finally:
            pw.stop()
    except Exception:  # noqa: BLE001 — 探测失败按“没有”处理
        return None
    return path if path and os.path.isfile(path) else None


def _apply_temp_env(tmp_dir: str) -> None:
    """把浏览器/Node/Chromium 的临时目录指向受控的 tmp_dir。

    受限沙箱里默认临时目录（如 macOS 的 /var/folders）常不可写，Chromium
    的进程单例初始化会失败；除 TMP/TEMP/TMPDIR 外，macOS 版 Chromium 还读取
    MAC_CHROMIUM_TMPDIR，必须一并设置。
    """
    os.makedirs(tmp_dir, exist_ok=True)
    for key in ("TMP", "TEMP", "TMPDIR", "MAC_CHROMIUM_TMPDIR"):
        os.environ[key] = tmp_dir


class BrowserDriver:
    def __init__(self, tmp_dir: str, headless: bool = True, cdp_url: str | None = None):
        self.tmp_dir = tmp_dir
        _apply_temp_env(tmp_dir)
        self._pw = sync_playwright().start()
        self._cdp_url = cdp_url
        # snapshot 时保存 aria ref；导航后失效。动作用 get_by_ref 惰性重解析，不持有 ElementHandle。
        self._aria_refs = []
        # 快照缓存：{signature, version, aria_refs}，供 meta.cache=true 时省 token。
        self._snapshot_cache = None
        # click 触发的下载统一落盘到这里（<workdir>/tmp/downloads），路径回传在 meta.downloads
        self._download_dir = os.path.join(tmp_dir, "downloads")
        try:
            if cdp_url:
                # 接管已运行的浏览器：连接其 DevTools 端口，不新开进程
                self._browser = self._pw.chromium.connect_over_cdp(cdp_url)
                pages = self._browser.contexts[0].pages if self._browser.contexts else []
                self._page = pages[0] if pages else self._browser.new_page()
            else:
                exe = None
                try:
                    exe = find_browser()
                except FileNotFoundError:
                    exe = None  # 系统没装浏览器：回退 Playwright 自带 Chromium
                try:
                    if exe:
                        self._browser = self._pw.chromium.launch(executable_path=exe, headless=headless)
                    else:
                        self._browser = self._pw.chromium.launch(headless=headless)
                except Exception as e:  # noqa: BLE001
                    if exe is None:
                        raise RuntimeError(
                            "未找到系统 Edge/Chrome，且 Playwright 自带 Chromium 不可用。"
                            "请设置环境变量 UUC_BROWSER_PATH，或执行 "
                            "`python -m playwright install chromium` 安装。"
                            f" 原始错误: {e}"
                        ) from e
                    raise
                self._page = self._browser.new_page()
        except Exception:
            # 启动/连接失败时 stop 掉已启动的 Playwright driver，避免 node 子进程泄漏
            try:
                self._pw.stop()
            except Exception:  # noqa: BLE001
                pass
            raise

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
            "observe": self._observe,
            "evaluate": self._evaluate,
        }
        fn = handlers.get(a.type)
        if fn is None:
            raise ValueError(f"browser driver 不支持动作: {a.type}")
        return fn(a)

    # ---- 各动作实现 ----
    def _clear_refs(self):
        self._aria_refs = []

    def invalidate_snapshot(self):
        """人工接管交还后失效旧快照与引用，迫使 agent 重新 snapshot。"""
        self._clear_refs()
        self._snapshot_cache = None

    # ---- 画面版本 / 高危动作标签（借鉴 Skydive：动作必须绑定它所依据的画面）----
    def _actionable_signature(self, snap: str, limit: int | None = None) -> tuple:
        """从 aria 快照文本算可动作树签名（与 _snapshot 的 signature 同构）。"""
        lim = int(limit if limit is not None else 40)
        parsed = [t for t in self._parse_aria(snap) if t[1] in _ACTIONABLE_ROLES][:lim]
        return tuple((role, name) for _, role, name in parsed)

    def _live_signature(self, limit: int | None = None) -> tuple:
        """实时 aria 可动作树签名。"""
        return self._actionable_signature(self._page.aria_snapshot(mode="ai"), limit)

    def _verify_version(self, a: Action, snap: str | None = None) -> None:
        """动作带 meta.version 时，校验它仍对应最近一次 snapshot 且页面未变。

        Skydive 式约束：过期画面不得授权输入。未带 version 时保持原行为。
        ``snap`` 可传入已取好的 aria 快照文本，避免同一次动作重复取树。
        """
        want = a.meta.get("version")
        if not want:
            return
        cache = self._snapshot_cache
        if not cache or want != cache["version"]:
            now = cache["version"] if cache else "无"
            raise StaleSnapshotError(
                f"version={want} 不是最近一次 snapshot 的 version（当前 {now}）；"
                f"请重新 snapshot 并复用最新 @eN"
            )
        try:
            if snap is None:
                live = self._live_signature(cache.get("limit"))
            else:
                live = self._actionable_signature(snap, cache.get("limit"))
        except Exception:  # noqa: BLE001 — 取不到实时树时不做 stale 判定
            return
        if live != cache["signature"]:
            new_version = hashlib.sha256(repr(live).encode("utf-8")).hexdigest()[:12]
            raise StaleSnapshotError(
                f"页面自 snapshot（version={want}）后已变化，旧引用可能指向别处；"
                f"请重新 snapshot（当前可动作树 version={new_version}）"
            )

    def _page_raw(self) -> tuple:
        """(url, title, aria 全文)，动作前后取一次即可同时服务版本校验与 changed 回执。"""
        try:
            snap = self._page.aria_snapshot(mode="ai")
        except Exception:  # noqa: BLE001
            snap = ""
        try:
            meta = (self._page.url, self._page.title())
        except Exception:  # noqa: BLE001
            meta = ("", "")
        return (*meta, snap)

    def label_of(self, target: str | None) -> str:
        """目标的可读名称（供运行时高危动作门判定）。"""
        if not target:
            return ""
        if target.startswith("@e"):
            try:
                idx = int(target[2:]) - 1
            except ValueError:
                return ""
            cache = self._snapshot_cache
            if cache and 0 <= idx < len(cache["signature"]):
                return cache["signature"][idx][1] or ""
            return ""
        m = _ROLE_TARGET.match(target)
        if m:
            return m.group(2) or ""
        # CSS 选择器：尽量解析首元素的 aria-label / 可见文本，防止用选择器绕过高危词判定。
        try:
            loc = self._page.locator(target).first
            name = loc.get_attribute("aria-label", timeout=300) or loc.inner_text(timeout=500)
            name = (name or "").strip()
            if name:
                return name[:200]
        except Exception:  # noqa: BLE001 — 解析不到就退回原始 selector 文本
            pass
        return target

    def _navigate(self, a: Action) -> Observation:
        assert_safe(a.target)  # 导航前过护栏：广告/引流域命中即拒绝（与 bsk 一致）
        self._page.goto(a.target, timeout=30000)
        self._clear_refs()  # 新页面中的 @eN 必须重新 snapshot，不能按序号复用
        self._snapshot_cache = None  # 页面更换后旧快照签名不再有意义
        return Observation(kind="text", text=self._page.title(), meta={"url": self._page.url})

    def _ensure_attached(self, loc, target: str) -> None:
        """@eN 引用解析后快速检查节点是否仍在 DOM。

        Playwright 的 locator 惰性解析，detach 后 click/fill 会一直等到 30s 超时。
        count() 不等待、立即返回当前匹配数，detach 时为 0，可快速失败提示重新 snapshot。
        """
        try:
            if loc.count() == 0:
                raise ValueError(f"引用 {target} 已失效（元素已从页面移除），请重新 snapshot")
        except ValueError:
            raise
        except Exception:  # noqa: BLE001
            pass  # count 本身失败（如页面导航中）时交给 click/fill 的正常等待逻辑

    def _save_downloads(self, pending: list) -> list[str]:
        """把 click 期间触发的下载落盘到 <tmp_dir>/downloads，返回保存路径（重名自动加序号）。"""
        saved: list[str] = []
        for dl in pending:
            try:
                name = os.path.basename(str(dl.suggested_filename or "") or "download.bin")
                if not name:
                    name = "download.bin"
                os.makedirs(self._download_dir, exist_ok=True)
                stem, ext = os.path.splitext(name)
                dest = os.path.join(self._download_dir, name)
                i = 1
                while os.path.exists(dest):
                    dest = os.path.join(self._download_dir, f"{stem}-{i}{ext}")
                    i += 1
                dl.save_as(dest)
                saved.append(dest)
            except Exception:  # noqa: BLE001 — 单个下载保存失败不影响动作本体结果
                continue
        return saved

    def _click(self, a: Action) -> Observation:
        before = self._page_raw()
        self._verify_version(a, snap=before[2])
        loc = self._resolve(a.target)
        self._ensure_attached(loc, a.target)
        pending: list = []

        def handler(dl):  # noqa: ANN001 — Playwright 会给回调对象挂内部属性，不能用内置方法
            pending.append(dl)

        can_watch = callable(getattr(self._page, "on", None)) and callable(
            getattr(self._page, "remove_listener", None))
        if can_watch:
            self._page.on("download", handler)
        try:
            loc.click()
            if can_watch:
                # 下载事件可能在 click 返回后才派发；短暂等一下，避免漏收或误把文件丢在临时目录
                try:
                    self._page.wait_for_timeout(100)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if can_watch:
                try:
                    self._page.remove_listener("download", handler)
                except Exception:  # noqa: BLE001
                    pass
        obs = Observation(kind="text", text=f"clicked {a.target}")
        obs.meta["changed"] = self._page_raw() != before
        if pending:
            files = self._save_downloads(pending)
            if files:
                obs.meta["downloads"] = files
        return obs

    def _fill(self, a: Action) -> Observation:
        before = self._page_raw()
        self._verify_version(a, snap=before[2])
        loc = self._resolve(a.target)
        self._ensure_attached(loc, a.target)
        loc.fill(a.value or "")
        obs = Observation(kind="text", text=f"filled {a.target}")
        obs.meta["changed"] = self._page_raw() != before
        return obs

    def _read(self, a: Action) -> Observation:
        if not a.target:
            return Observation(kind="text", text=self._page.title())
        self._verify_version(a)
        el = self._resolve(a.target)
        text = el.inner_text()  # detach 等错误照旧向外传播，不伪报空字符串
        if not text:
            # 图标按钮、纯图片链接等无文本元素：仅对 input/textarea/select 回退读值，
            # 避免对任意非输入元素调用 input_value() 抛异常。
            try:
                tag = el.evaluate("e => (e.tagName || '').toLowerCase()")
                if tag in ("input", "textarea", "select"):
                    typ = el.evaluate("e => (e.type || '').toLowerCase()")
                    if typ == "password":
                        # 密码框不读不发：只回掩码，不回传口令明文
                        return Observation(kind="text", text="••••••", meta={"redacted": True})
                    text = el.input_value()
            except Exception:  # noqa: BLE001
                pass
        return Observation(kind="text", text=text)

    def _press(self, a: Action) -> Observation:
        if not a.value:
            raise ValueError("press 需要 value，例如 Control+A 或 Enter")
        before = self._page_raw()
        self._verify_version(a, snap=before[2])
        self._page.keyboard.press(a.value)
        obs = Observation(kind="text", text=f"pressed {a.value}")
        obs.meta["changed"] = self._page_raw() != before
        return obs

    def _screenshot(self, a: Action) -> Observation:
        path = a.artifact or os.path.join(self.tmp_dir, "shot.png")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._page.screenshot(path=path)
        return Observation(kind="screenshot", artifact=path)

    def _parse_aria(self, snap: str) -> list[tuple[str, str, str]]:
        """把 aria_snapshot(mode='ai') 的 YAML 解析为 [(ref, role, name), ...]，保持树序。"""
        parsed = []
        for line in snap.splitlines():
            m = _ARIA_REF_RE.search(line)
            if not m:
                continue
            ref = m.group(1)
            prefix = line[:m.start()]
            role_m = _ARIA_ROLE_RE.search(prefix)
            role = role_m.group(1) if role_m else "element"
            name_m = _ARIA_NAME_RE.search(prefix)
            name = name_m.group(1) if name_m else ""
            parsed.append((ref, role, name))
        return parsed

    def _snapshot(self, a: Action) -> Observation:
        # 一次 aria_snapshot 拿整棵无障碍树，替代旧实现逐个建 ElementHandle 的多次往返。
        snap = self._page.aria_snapshot(mode="ai")
        try:
            limit = int(a.meta.get("max_elements", 40))
        except (TypeError, ValueError):
            limit = 40  # max_elements 为 null 或非数字时回退默认，不因参数崩溃
        parsed = [t for t in self._parse_aria(snap) if t[1] in _ACTIONABLE_ROLES][:limit]
        signature = tuple((role, name) for _, role, name in parsed)

        if (a.meta.get("cache") and self._snapshot_cache is not None
                and signature == self._snapshot_cache["signature"]):
            # 可动作树未变：复用上次引用，只回版本标记，不重发整树（省 token）。
            self._aria_refs = list(self._snapshot_cache["aria_refs"])
            return Observation(
                kind="snapshot", text="", refs=[],
                meta={"count": len(parsed), "ref_scope": "snapshot",
                      "unchanged": True, "version": self._snapshot_cache["version"]},
            )

        self._clear_refs()
        self._aria_refs = [ref for ref, _, _ in parsed]
        refs = [
            Ref(id=f"@e{i+1}", kind=role, name=name, extra={"aria_ref": aria_ref})
            for i, (aria_ref, role, name) in enumerate(parsed)
        ]
        text = "\n".join(
            f"[{i+1}] {r.kind}{(' ' + r.name) if r.name else ''}" for i, r in enumerate(refs)
        )
        version = hashlib.sha256(repr(signature).encode("utf-8")).hexdigest()[:12]
        self._snapshot_cache = {
            "signature": signature,
            "version": version,
            "aria_refs": list(self._aria_refs),
            "limit": limit,
        }
        meta = {"count": len(refs), "ref_scope": "snapshot", "version": version, "unchanged": False}
        if a.meta.get("include_yaml"):
            meta["aria_yaml"] = snap
        return Observation(kind="snapshot", text=text, refs=refs, meta=meta)

    def _structured_stats(self) -> dict:
        return self._page.evaluate(_STRUCTURED_STATS_JS, _SELECTOR)

    def _observe(self, a: Action) -> Observation:
        """结构化优先观察：结构化不可用时截图兜底（视觉交给调用方分析）。

        决策规则（确定性、可测）：
        1. meta.force_vision=True → 强制视觉。
        2. canvas 面积占比 >= 0.3 且可交互元素 < min_structured_elements → 视觉兜底（canvas_dominated）。
        3. 可见可交互元素 == 0 → 视觉兜底（no_interactive_elements）。
        4. 否则 → 结构化快照。
        """
        stats = self._structured_stats()
        try:
            min_elements = int(a.meta.get("min_structured_elements", 2))
        except (TypeError, ValueError):
            min_elements = 2  # null/非数字回退默认，避免与 int 比较时 TypeError
        if a.meta.get("force_vision"):
            source, reason = "vision", "force_vision"
        elif stats["canvas_area_ratio"] >= 0.3 and stats["visible_interactives"] < min_elements:
            source, reason = "vision", "canvas_dominated"
        elif stats["visible_interactives"] == 0:
            source, reason = "vision", "no_interactive_elements"
        else:
            source, reason = "structured", "sufficient"

        if source == "structured":
            observation = self._snapshot(a)
            observation.meta.update({
                "observation_source": source,
                "needs_vision": False,
                "decision_reason": reason,
                "structured_stats": stats,
            })
            return observation
        # 视觉兜底：不保留旧结构化引用，产出截图由调用方做视觉分析。
        self._clear_refs()
        path = a.artifact or os.path.join(self.tmp_dir, "observe.png")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._page.screenshot(path=path)
        return Observation(
            kind="screenshot", artifact=path,
            meta={"observation_source": source, "needs_vision": True,
                  "decision_reason": reason, "structured_stats": stats},
        )

    def _evaluate(self, a: Action) -> Observation:
        val = self._page.evaluate(a.value)
        return Observation(kind="text", text=str(val))

    # ---- 定位：@eN 引用 / CSS / role= 语义定位器 ----
    def _resolve(self, target: str):
        if not target:
            raise ValueError("该动作需要 target")
        if target.startswith("@e"):
            try:
                idx = int(target[2:]) - 1
            except ValueError:
                raise ValueError(f"非法引用 {target}：@e 后必须是数字，请重新 snapshot") from None
            if idx < 0 or idx >= len(self._aria_refs):
                raise ValueError(f"引用 {target} 已失效或不存在，请重新 snapshot")
            resolve = getattr(self._page, "get_by_ref", None)
            if resolve is None:
                # 裸 AttributeError 让人无从下手；这里给出可执行的修复指引。
                raise RuntimeError(
                    f"当前 playwright 缺少 Page.get_by_ref，无法解析 {target}。"
                    f"请升级：pip install -U 'playwright>=1.65'（实测 1.62.0 无、1.65.1 有），"
                    f"或改用 CSS 选择器 / role=button name=... 定位。"
                )
            return resolve(self._aria_refs[idx])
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
