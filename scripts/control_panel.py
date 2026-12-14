"""接管/交还控制面板：常驻小窗口，点一下切换控制权（替代输 ucu handoff 命令）。

窗口显示「谁在控制」，按钮在「我来接管 / 交还 Agent」间切换；
底层写 <workdir>/control.json，与 agent 端共用同一 ControlChannel（fail-closed）。

用法：
  python scripts/control_panel.py --workdir <同一目录> [--ontop]

workdir 默认与 `ucu handoff` 一致：%LOCALAPPDATA%\\ucu\\work。
"""
from __future__ import annotations

import argparse
import os
import sys
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from control import ControlChannel  # noqa: E402


def _default_workdir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.join(base, "ucu", "work")


def toggle_target(state: str) -> str:
    """点按钮后应切到的控制方：human→agent（交还）、其余→human（接管）。"""
    return "agent" if state == "human" else "human"


def display_state(state: str) -> tuple[str, str, str, str]:
    """返回 (状态文字, 状态颜色, 按钮文字, 按钮背景色)。"""
    if state == "human":
        return ("当前：你 控制", "#c0392b", "交还 Agent", "#27ae60")
    return ("当前：Agent 控制", "#2c3e50", "我来接管", "#e67e22")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="人机协作控制面板（接管/交还，点一下切换）")
    ap.add_argument("--workdir", default=_default_workdir(),
                    help="控制权文件目录，须与 agent 端一致（默认 %%LOCALAPPDATA%%\\ucu\\work）")
    ap.add_argument("--ontop", action="store_true", help="窗口置顶")
    ap.add_argument("--poll-ms", type=int, default=500, help="状态轮询间隔毫秒")
    return ap


def main() -> None:
    args = build_parser().parse_args()
    ch = ControlChannel(args.workdir)

    root = tk.Tk()
    root.title("人机协作控制")
    root.geometry("270x120")
    root.resizable(False, False)
    if args.ontop:
        root.attributes("-topmost", True)

    status = tk.Label(root, font=("Microsoft YaHei UI", 13, "bold"), text="连接中…")
    status.pack(pady=(14, 6))

    btn = tk.Button(root, font=("Microsoft YaHei UI", 12, "bold"),
                    width=15, relief="flat", fg="white", cursor="hand2")

    def toggle() -> None:
        # 点一下：human → agent（交还）、agent → human（接管）
        ch.handoff(toggle_target(ch.state()))
        refresh()

    btn.config(command=toggle)
    btn.pack(pady=(2, 8))

    def refresh() -> None:
        text, fg, btn_text, btn_bg = display_state(ch.state())
        status.config(text=text, fg=fg)
        btn.config(text=btn_text, bg=btn_bg, activebackground=btn_bg)
        root.after(args.poll_ms, refresh)

    refresh()
    root.mainloop()


if __name__ == "__main__":
    main()
