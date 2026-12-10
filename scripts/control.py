"""控制权通道：agent 与人工共享浏览器时的接管/交还状态。

文件 <work_dir>/control.json 记录当前控制方（agent | human）与交还备注。
- agent 在变更型浏览器动作（navigate/click/fill/press）前检查：人工接管时阻塞，直到交还。
- 人工随时 `ucu handoff --to human` 接管、`ucu handoff --to agent` 交还，无需 agent 主动询问。
- 双方写同一文件（原子落盘），默认 agent 控制、fail-closed。
"""
from __future__ import annotations

import json
import os
import time


class ControlChannel:
    def __init__(self, work_dir: str):
        self.work_dir = work_dir
        os.makedirs(work_dir, exist_ok=True)
        self.path = os.path.join(work_dir, "control.json")
        if not os.path.exists(self.path):
            self.handoff("agent")

    def _read(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            data = {}
        if data.get("controller") not in ("agent", "human"):
            data = {"controller": "agent", "note": "", "since": ""}
        return data

    def handoff(self, to: str, note: str = "") -> None:
        if to not in ("agent", "human"):
            raise ValueError(f"未知控制方: {to}")
        data = {"controller": to, "note": note or "",
                "since": time.strftime("%Y-%m-%dT%H:%M:%S")}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, self.path)  # 原子落盘

    def state(self) -> str:
        return self._read()["controller"]

    def wait_agent(self, timeout: float = 300.0) -> tuple[bool, str]:
        """阻塞到控制权回到 agent，返回 (是否等待过, 人工交还时的 note)。

        - 当前已是 agent：立即返回 (False, "")。
        - 当前是 human：轮询直到交还或超时；超时抛 TimeoutError（fail-closed）。
        """
        deadline = time.monotonic() + timeout
        waited = False
        while True:
            data = self._read()
            if data["controller"] == "agent":
                return waited, data.get("note", "") or ""
            waited = True
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"人工接管超过 {timeout:.0f}s 未交还 agent；"
                    f"请人工执行 `ucu handoff --to agent` 或写 {self.path}"
                )
            time.sleep(0.1)
