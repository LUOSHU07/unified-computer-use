"""桌面驱动：Windows UI Automation（uiautomation 库）。

原则：
- 按控件实际暴露的 ValuePattern/InvokePattern 操作，不支持时明确报错。
- snapshot 与 @eN 解析共用同一控件对象池，防止双重枚举造成错位。
- navigate 启动的新窗口优先按进程身份绑定（启动进程本身及其子进程），
  避免误操作用户已有窗口。
- Windows 11 打包应用（如记事本）由系统代理进程持有窗口，启动进程与窗口
  进程之间可能既非同一 PID 也无父子关系；此时必须显式 allow_reuse，且仍
  要求“新窗口 + 同一可执行文件 + 唯一候选”。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

from protocol import Action, Observation, Ref

try:  # psutil 用于可靠的进程名/父子关系查询，打包应用的 UIA exeName 不可信
    import psutil
except ImportError:  # pragma: no cover
    psutil = None


def _auto():
    """延迟导入 uiautomation：非 Windows 平台 import 本模块时不应失败。

    仅 Windows 的桌面动作会真正用到它；`ucu doctor` 在 macOS/Linux 上
    导入 runtime 时也经过这里，所以把导入推迟到调用点。
    """
    if sys.platform != "win32":
        raise RuntimeError(
            f"桌面驱动（Windows UI Automation）仅支持 Windows，当前平台为 {sys.platform}"
        )
    try:
        import uiautomation as auto
    except ImportError as e:
        raise RuntimeError(f"缺少 uiautomation 依赖，请先 pip install uiautomation：{e}") from e
    return auto

_INTERACTIVE_TYPES = {
    "ButtonControl", "MenuItemControl", "TabItemControl", "EditControl",
    "DocumentControl", "HyperlinkControl", "CheckBoxControl", "ComboBoxControl",
    "ListItemControl",
}

# 桌面 navigate 的本质是"启动任意可执行文件"。默认拒绝解释器类程序，
# 防止被诱导的 agent 动作通过 cmd/powershell/脚本宿主执行任意命令。
# 确需启动设 UUC_ALLOW_DANGEROUS_EXEC=1。
_DANGEROUS_EXECUTABLES = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
    "mshta.exe", "regsvr32.exe", "rundll32.exe", "bash.exe", "wt.exe",
}


def _exe_name(pid: int) -> str:
    """返回进程可执行文件名（小写）；查询失败返回空串。"""
    if psutil is not None:
        try:
            return psutil.Process(pid).name().casefold()
        except Exception:  # noqa: BLE001
            return ""
    try:
        for p in _auto().GetProcesses(detailedInfo=False):
            if p.pid == pid:
                return (p.exeName or "").casefold()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _title_key(name: str) -> tuple[str, str]:
    """把“文件名 - 应用名”拆成 (去扩展名的文件名, 应用名)。

    Windows 11 记事本标题是否带 .txt 取决于系统“隐藏已知文件扩展名”设置，
    故比较时忽略扩展名，避免绑定随机器设置漂移。
    """
    name = name or ""
    base, sep, app = name.partition(" - ")
    if not sep:
        return name.strip().casefold(), ""
    stem = os.path.splitext(base)[1]
    if stem:
        base = base[: -len(stem)]
    return base.strip().casefold(), app.strip().casefold()


class DesktopDriver:
    def __init__(self):
        self.window = None
        self._process = None
        self._refs = {}
        self._owns_window = False

    def execute(self, a: Action) -> Observation:
        handlers = {
            "navigate": self._launch,      # 桌面语境下 = 启动应用
            "fill": self._fill,
            "read": self._read,
            "click": self._click,
            "snapshot": self._snapshot,
        }
        fn = handlers.get(a.type)
        if fn is None:
            raise ValueError(f"desktop driver 不支持动作: {a.type}")
        return fn(a)

    # ---- 实现 ----
    @staticmethod
    def _top_windows(class_name: str):
        windows = []
        try:
            children = _auto().GetRootControl().GetChildren()
        except Exception as e:  # noqa: BLE001
            # UIA 树瞬时不可用（应用启动初期 COM 未就绪），返回空让调用方重试。
            if os.environ.get("UCU_DEBUG_BIND"):
                print(f"[top_windows] GetChildren 异常 {type(e).__name__}: {e}", flush=True)
            return windows
        for ctrl in children:
            try:
                if ctrl.ClassName == class_name:
                    windows.append(ctrl)
            except Exception:
                continue
        if os.environ.get("UCU_DEBUG_BIND"):
            print(f"[top_windows] class={class_name!r} -> {len(windows)} 个窗口", flush=True)
        return windows

    def _terminate_process(self) -> None:
        """终止并清空 Popen 出来的进程，避免孤儿进程累积。"""
        if self._process is not None:
            try:
                if self._process.poll() is None:
                    self._process.terminate()
            except Exception:  # noqa: BLE001
                pass
            self._process = None

    def _cleanup_owned(self) -> None:
        """清理上一次自己持有的窗口与进程（复用绑定窗口不动）。"""
        if self.window is not None and self._owns_window:
            try:
                self.window.GetWindowPattern().Close()
            except Exception:  # noqa: BLE001
                pass
        self._terminate_process()
        self.window = None
        self._owns_window = False
        self._refs = {}

    def _launch(self, a: Action) -> Observation:
        if not a.target:
            raise ValueError("桌面 navigate 需要 target=应用可执行文件路径")
        exe_name = os.path.basename(a.target).casefold()
        if exe_name in _DANGEROUS_EXECUTABLES and os.environ.get("UUC_ALLOW_DANGEROUS_EXEC") != "1":
            raise ValueError(
                f"桌面 navigate 拒绝启动解释器类程序 {exe_name}；"
                f"确需启动设 UUC_ALLOW_DANGEROUS_EXEC=1"
            )
        class_name = a.meta.get("class_name", "Notepad")
        expected_name = a.meta.get("window_name")
        args = a.meta.get("args", [])
        if not isinstance(args, list) or any(not isinstance(x, str) for x in args):
            raise ValueError("桌面 navigate 的 meta.args 必须是字符串列表")
        # 重复 navigate 前先清掉上一次自己持有的窗口与进程，避免孤儿进程累积
        self._cleanup_owned()
        baseline_windows = self._top_windows(class_name)
        before = {c.NativeWindowHandle for c in baseline_windows}
        baseline_pids = {c.ProcessId for c in baseline_windows}
        # 以临时目录为 cwd 启动应用：搜狗输入法等组件会在进程 cwd 下误建
        # `%SystemDrive%/ProgramData/...` 目录，历史上曾污染仓库；需要时用 meta.cwd 覆盖。
        cwd = a.meta.get("cwd") or tempfile.gettempdir()
        if not os.path.isdir(cwd):
            cwd = None
        self._process = subprocess.Popen([a.target, *args], cwd=cwd)
        self._refs = {}
        launched_pids = {self._process.pid}
        deadline = time.monotonic() + 15
        chosen = None
        binding = None
        try:
            while time.monotonic() < deadline:
                # 启动进程可能把窗口交给自己的子进程（打包应用/单实例转交）。
                if psutil is not None:
                    try:
                        launched_pids |= {c.pid for c in
                                          psutil.Process(self._process.pid).children(recursive=True)}
                    except Exception:  # noqa: BLE001
                        pass
                all_windows = self._top_windows(class_name)
                new_windows = [c for c in all_windows if c.NativeWindowHandle not in before]
                candidates = [
                    c for c in all_windows
                    if not expected_name or _title_key(c.Name) == _title_key(expected_name)
                ]
                # 进程身份永远是最高优先级，防止把外部同类新窗口误认为本任务窗口。
                same_pid = [c for c in candidates if c.ProcessId in launched_pids]
                if len(same_pid) == 1:
                    chosen = same_pid[0]
                    binding = "pid" if chosen.ProcessId == self._process.pid else "pid-child"
                    break
                if len(same_pid) > 1:
                    raise RuntimeError("启动进程名下出现多个同类新窗口，为避免误操作已停止绑定")
                # UWP/单实例应用（如 Win11 记事本）常把新文档开进**已存在窗口**的标签页，
                # hwnd 不变、只有标题改成新文档名，因此不能用"新窗口"作为判据。
                # 判据改为：标题等于本次唯一文件名（uuid 命名，不可能与用户文档撞名）
                # + 窗口进程 exe 与启动目标同名 + 唯一候选，且必须调用方显式 allow_reuse。
                if a.meta.get("allow_reuse", False) and candidates:
                    exe_hits = [c for c in candidates
                                if _exe_name(c.ProcessId) == exe_name
                                and c.NativeWindowHandle not in before]
                    if os.environ.get("UCU_DEBUG_BIND"):
                        print(f"[bind] candidates={[(c.ProcessId, c.Name) for c in candidates]} "
                              f"exe_hits={[c.ProcessId for c in exe_hits]} exe={exe_name!r}", flush=True)
                    if len(exe_hits) == 1:
                        chosen = exe_hits[0]
                        binding = "confirmed-exe-title"
                        break
                    if len(exe_hits) > 1:
                        raise RuntimeError(
                            "同一 exe 名下出现多个同标题窗口，为避免误操作已停止绑定"
                        )
                # 只有"启动进程已退出且没有出现任何同类新窗口"才提前放弃；
                # 窗口标题尚未更新（如记事本初始 "Untitled"）不能作为放弃理由。
                # 但 allow_reuse 复用已有窗口时，单实例应用常"二次启动即退出且无新 hwnd"，
                # 此时不能据此放弃，应等满 deadline 让标题匹配有机会命中。
                if (self._process.poll() is not None and not new_windows
                        and not a.meta.get("allow_reuse", False)):
                    break
                time.sleep(0.5)
        except BaseException:
            # 绑定失败/被中断时，不能留下刚 Popen 出来的孤儿进程
            self._terminate_process()
            raise
        if chosen is None:
            observed = [
                {"pid": c.ProcessId, "hwnd": c.NativeWindowHandle,
                 "exe": _exe_name(c.ProcessId) or "?",
                 "name": c.Name,
                 "new": c.NativeWindowHandle not in before}
                for c in self._top_windows(class_name)
            ]
            popen_pid = self._process.pid if self._process is not None else None
            self._terminate_process()
            raise RuntimeError(
                f"未确认新启动的窗口 class={class_name}, popen_pid={popen_pid}, "
                f"launched_pids={sorted(launched_pids)}, baseline_pids={sorted(baseline_pids)}, "
                f"expected_name={expected_name!r}, observed={observed}；"
                "Windows 11 打包应用由系统代理进程持有窗口时，进程身份不可用，"
                "需评估后显式设置 meta.allow_reuse=true（仍要求新窗口且 exe 同名唯一）"
            )
        self.window = _auto().WindowControl(element=chosen.Element)
        # 只有进程身份可证明归属时才算"本驱动的窗口"；复用绑定不算，避免误关用户窗口。
        self._owns_window = binding in ("pid", "pid-child")
        return Observation(kind="text", text=self.window.Name,
                           meta={"exe": a.target, "pid": chosen.ProcessId, "binding": binding,
                                 "owns_window": self._owns_window})

    def _resolve_ref(self, target: str):
        ctrl = self._refs.get(target)
        if ctrl is None:
            raise ValueError(f"引用 {target} 已失效或不存在，请重新 snapshot")
        return ctrl

    def label_of(self, target: str | None) -> str:
        """目标的可读名称（供运行时高危动作门判定）。"""
        if not target:
            return ""
        if target.startswith("@e"):
            ctrl = self._refs.get(target)
            if ctrl is None:
                return ""
            try:
                return ctrl.Name or ""
            except Exception:  # noqa: BLE001
                return ""
        return target

    def _by_target(self, target: str):
        if target.startswith("@e"):
            return self._resolve_ref(target)
        if self.window is None:
            raise RuntimeError("尚无桌面窗口，请先 navigate 启动应用")
        ctrl = self.window.Control(searchDepth=15, Name=target)
        if not ctrl.Exists(2):
            raise RuntimeError(f"未找到目标控件: {target}")
        # 通用 Control() 返回的是基类，没有 GetValuePattern/GetInvokePattern 等
        # 类型化 getter（实测基类 Control 上都不存在），按名称 click/fill/read 会
        # 必然 AttributeError。这里转成真实控件类型（EditControl/ButtonControl/...）。
        return _auto().Control.CreateControlFromElement(ctrl.Element)

    def _doc(self, target: str | None = None):
        if target:
            doc = self._by_target(target)
            if not doc.Exists(2):
                raise RuntimeError(f"未找到目标控件: {target}")
            return doc
        if self.window is None:
            raise RuntimeError("尚无桌面窗口，请先 navigate 启动应用")
        doc = self.window.DocumentControl(searchDepth=15)
        if not doc.Exists(3):
            doc = self.window.EditControl(searchDepth=15)
        if not doc.Exists(3):
            raise RuntimeError("未找到支持文本读写的 Document/Edit 控件")
        return doc

    def _fill(self, a: Action) -> Observation:
        doc = self._doc(a.target)
        try:
            doc.GetValuePattern().SetValue(a.value or "")
        except Exception as e:
            raise RuntimeError(f"目标控件不支持 ValuePattern 写入: {e}") from e
        return Observation(kind="text", text=f"typed {a.value or ''}")

    def _read(self, a: Action) -> Observation:
        doc = self._doc(a.target)
        # 只有 Edit/Document 等控件类型才有 GetValuePattern 方法；Button/MenuItem 等
        # 类型上根本没有该方法（AttributeError），同样按"无 ValuePattern"回退。
        try:
            pattern = doc.GetValuePattern()
        except AttributeError:
            pattern = None
        if pattern is None:
            # 非编辑控件（如按钮）无 ValuePattern，只能通过无障碍名称回退并显式标记
            return Observation(kind="text", text=doc.Name, meta={"fallback": True})
        return Observation(kind="text", text=pattern.Value)

    def _click(self, a: Action) -> Observation:
        if not a.target:
            raise ValueError("click 需要 target")
        ctrl = self._by_target(a.target)
        if not ctrl.Exists(2):
            raise RuntimeError(f"未找到目标控件: {a.target}")
        try:
            pattern = ctrl.GetInvokePattern()
            if pattern is None:
                raise RuntimeError("控件未提供 InvokePattern")
            pattern.Invoke()
        except Exception as e:
            raise RuntimeError(f"目标控件不支持 InvokePattern 点击: {e}") from e
        return Observation(kind="text", text=f"clicked {a.target}")

    def _snapshot(self, a: Action) -> Observation:
        if self.window is None:
            raise RuntimeError("尚无桌面窗口，请先 navigate 启动应用")
        refs = []
        self._refs = {}
        for ctrl, depth in _auto().WalkControl(self.window, includeTop=False, maxDepth=15):
            ct = ctrl.ControlTypeName
            if ct not in _INTERACTIVE_TYPES:
                continue
            name = (ctrl.Name or "").strip()[:80]
            if not name:
                name = ctrl.AutomationId or ctrl.ClassName or ct.replace("Control", "")
            ref_id = f"@e{len(refs)+1}"
            self._refs[ref_id] = ctrl
            refs.append(Ref(
                id=ref_id, kind=ct.replace("Control", "").lower(), name=name,
                extra={"depth": depth, "control_type": ct,
                       "automation_id": ctrl.AutomationId or ""},
            ))
            if len(refs) >= 50:
                break
        text = "\n".join(f"[{i+1}] {r.kind} {r.name}" for i, r in enumerate(refs))
        return Observation(kind="snapshot", text=text, refs=refs,
                           meta={"count": len(refs), "ref_scope": "snapshot"})

    def close(self):
        # 只关闭本驱动自己启动并持有的窗口。复用绑定（confirmed-exe-title）的窗口
        # 可能是用户已有窗口，往往还含其他标签页，关闭会连带丢掉用户内容，故不关闭。
        self._cleanup_owned()
