"""桌面驱动：Windows UI Automation（uiautomation 库）。

原则：
- 按控件实际暴露的 ValuePattern/InvokePattern 操作，不支持时明确报错。
- snapshot 与 @eN 解析共用同一控件对象池，防止双重枚举造成错位。
- navigate 启动的新窗口优先按子进程 PID 绑定，避免误操作用户已有窗口。
"""
from __future__ import annotations

import os
import subprocess
import time

import uiautomation as auto

from protocol import Action, Observation, Ref

_INTERACTIVE_TYPES = {
    "ButtonControl", "MenuItemControl", "TabItemControl", "EditControl",
    "DocumentControl", "HyperlinkControl", "CheckBoxControl", "ComboBoxControl",
    "ListItemControl",
}


class DesktopDriver:
    def __init__(self):
        self.window = None
        self._process = None
        self._refs = {}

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
        for ctrl in auto.GetRootControl().GetChildren():
            try:
                if ctrl.ClassName == class_name:
                    windows.append(ctrl)
            except Exception:
                continue
        return windows

    def _launch(self, a: Action) -> Observation:
        if not a.target:
            raise ValueError("桌面 navigate 需要 target=应用可执行文件路径")
        class_name = a.meta.get("class_name", "Notepad")
        expected_name = a.meta.get("window_name")
        args = a.meta.get("args", [])
        if not isinstance(args, list) or any(not isinstance(x, str) for x in args):
            raise ValueError("桌面 navigate 的 meta.args 必须是字符串列表")
        baseline_windows = self._top_windows(class_name)
        before = {c.NativeWindowHandle for c in baseline_windows}
        baseline_pids = {c.ProcessId for c in baseline_windows}
        self._process = subprocess.Popen([a.target, *args])
        self._refs = {}
        deadline = time.monotonic() + 15
        chosen = None
        binding = None
        while time.monotonic() < deadline:
            candidates = [
                c for c in self._top_windows(class_name)
                if not expected_name or c.Name == expected_name
            ]
            # 进程身份永远是最高优先级，防止把外部同类新窗口误认为本任务窗口。
            same_pid = [c for c in candidates if c.ProcessId == self._process.pid]
            if len(same_pid) == 1:
                chosen = same_pid[0]
                binding = "pid"
                break
            # UWP/单实例应用可能复用旧进程，也可能由启动器转交给新进程。必须调用方
            # 显式允许；候选只接受旧实例 PID 或与目标 exe 同名的新进程，拒绝异类窗口。
            new_windows = [c for c in candidates if c.NativeWindowHandle not in before]
            if a.meta.get("allow_reuse", False) and new_windows:
                exe_name = os.path.basename(a.target).casefold()
                matching_pids = baseline_pids | {
                    p.pid for p in auto.GetProcesses(detailedInfo=False)
                    if p.exeName.casefold() == exe_name
                }
                reused_new = [c for c in new_windows if c.ProcessId in matching_pids]
                if len(reused_new) == 1:
                    chosen = reused_new[0]
                    binding = "confirmed-exe-new-window"
                    break
                if len(reused_new) > 1:
                    raise RuntimeError("复用进程同时出现多个同类新窗口，为避免误操作已停止绑定")
            if self._process.poll() is not None and not candidates:
                break
            time.sleep(0.5)
        if chosen is None:
            observed = [
                {"pid": c.ProcessId, "hwnd": c.NativeWindowHandle,
                 "new": c.NativeWindowHandle not in before}
                for c in self._top_windows(class_name)
            ]
            raise RuntimeError(
                f"未确认新启动的窗口 class={class_name}, popen_pid={self._process.pid}, "
                f"baseline_pids={sorted(baseline_pids)}, observed={observed}；"
                "若应用复用了已有进程，请评估后显式设置 meta.allow_reuse=true"
            )
        self.window = auto.WindowControl(element=chosen.Element)
        return Observation(kind="text", text=self.window.Name,
                           meta={"exe": a.target, "pid": chosen.ProcessId, "binding": binding})

    def _resolve_ref(self, target: str):
        ctrl = self._refs.get(target)
        if ctrl is None:
            raise ValueError(f"引用 {target} 已失效或不存在，请重新 snapshot")
        return ctrl

    def _by_target(self, target: str):
        if target.startswith("@e"):
            return self._resolve_ref(target)
        return self.window.Control(searchDepth=15, Name=target)

    def _doc(self, target: str | None = None):
        if target:
            doc = self._by_target(target)
            if not doc.Exists(2):
                raise RuntimeError(f"未找到目标控件: {target}")
            return doc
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
        try:
            val = doc.GetValuePattern().Value
            return Observation(kind="text", text=val)
        except Exception:
            # 非编辑控件（如按钮）只能通过无障碍名称回退，并显式标记 fallback
            return Observation(kind="text", text=doc.Name, meta={"fallback": True})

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
        for ctrl, depth in auto.WalkControl(self.window, includeTop=False, maxDepth=15):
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
        # 只关闭本驱动绑定的窗口，不批量结束用户进程。
        if self.window is not None:
            try:
                self.window.GetWindowPattern().Close()
            except Exception:
                pass
        self._refs = {}
