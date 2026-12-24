"""人机协作层：文件通道的阻塞式人工裁决门。

三种原语统一走请求/响应文件通道（fail-closed）：
- 原语在 <work_dir>/hre/req_<id>.json 落盘请求，随后阻塞轮询 res_<id>.json 直到超时。
- 人工通过 `ucu answer --id <id> --decision approve|deny|done` 或直接写响应文件给出裁决。
- 默认 fail-closed：超时、拒绝或未知裁决都按拒绝处理，不猜测、不放行。

此前的 meta.allow 模拟裁决已移除；阻塞式人工确认门现为真实实现。
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid

from protocol import Action, Observation


def _timeout_seconds(a: Action, default: float = 300.0) -> float:
    """meta.timeout 为 null/非数字时回退默认值，不让 float() 崩溃。"""
    raw = a.meta.get("timeout", default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


class HumanInTheLoop:
    def __init__(self, work_dir: str, control=None):
        self.work_dir = work_dir
        self.hre_dir = os.path.join(work_dir, "hre")
        os.makedirs(self.hre_dir, exist_ok=True)
        self.control = control  # ControlChannel，用于 cooperate 的接管/交还

    # ---- 请求/响应文件 ----
    def _req_path(self, id: str) -> str:
        return os.path.join(self.hre_dir, f"req_{id}.json")

    def _res_path(self, id: str) -> str:
        return os.path.join(self.hre_dir, f"res_{id}.json")

    def _write_request(self, id: str, type_: str, a: Action) -> str:
        path = self._req_path(id)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({
                "id": id,
                "type": type_,
                "target": a.target,
                "prompt": a.value,
                "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }, f, ensure_ascii=False)
        os.replace(tmp, path)  # 原子落盘，避免并发读方看到半写文件
        return path

    def _read_response(self, id: str) -> dict | None:
        path = self._res_path(id)
        if not os.path.exists(path):
            return None
        for _ in range(5):  # 容忍人工仍在写入的瞬间
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if data.get("id") == id else None
            except (json.JSONDecodeError, OSError):
                time.sleep(0.05)
        return None

    def _block(self, id: str, a: Action, allowed: tuple[str, ...], deny_msg: str) -> dict:
        timeout = _timeout_seconds(a)
        choices = "|".join(allowed) + "|deny"
        # 阻塞前先把"怎么应答"写到 stderr，保证 run/session/daemon 三种模式下人都能看到。
        print(f"[ucu] 人工裁决待处理: type={a.type} id={id} "
              f"target={a.target or ''} prompt={a.value or ''}",
              file=sys.stderr, flush=True)
        print(f"[ucu] 请应答: ucu answer --workdir {self.work_dir} --id {id} "
              f"--decision <{choices}> [--text ...]（超时 {timeout:.0f}s 后 fail-closed）",
              file=sys.stderr, flush=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            # 人工 `ucu stop` 时立即结束等待（借鉴 Skydive：随时可中断）
            if self.control is not None:
                stop_fn = getattr(self.control, "stop_requested", None)
                if callable(stop_fn):
                    try:
                        stopped = stop_fn()
                    except Exception:  # noqa: BLE001 — 控制权文件读失败不阻塞本门
                        stopped = False
                    if stopped is True:
                        raise PermissionError(
                            f"人工已停止（ucu stop）: {a.target or a.value or ''}"
                        )
            res = self._read_response(id)
            if res is not None:
                decision = res.get("decision", "")
                if decision in allowed:
                    return res
                # 拒绝或未知裁决一律 fail-closed
                raise PermissionError(f"{deny_msg}: {a.target or a.value or ''}")
            time.sleep(0.05)
        raise TimeoutError(
            f"人工未在 {timeout:.1f}s 内响应，请求 id={id}；"
            f"请用 `ucu answer --id {id} --decision <{choices}>` 或写 {self._res_path(id)}"
        )

    # ---- 三原语 ----
    def _request_help(self, a: Action) -> Observation:
        id = uuid.uuid4().hex[:12]
        artifact = self._write_request(id, "request_help", a)
        res = self._block(id, a, ("approve",), "人工拒绝协助")
        return Observation(kind="help", text=res.get("text") or a.value or "",
                           artifact=artifact, meta={"id": id, "decision": res.get("decision")})

    def _borrow_confirm(self, a: Action) -> Observation:
        id = uuid.uuid4().hex[:12]
        artifact = self._write_request(id, "borrow_confirm", a)
        res = self._block(id, a, ("approve",), "人工拒绝借用")
        return Observation(kind="text", text=f"borrow granted: {a.target}",
                           artifact=artifact, meta={"id": id, "decision": res.get("decision")})

    def _cooperate(self, a: Action) -> Observation:
        # agent 让出控制权给人工，阻塞到人工交还；返回人工交还时的 note。
        if self.control is None:
            raise RuntimeError("cooperate 需要控制权通道（ControlChannel）")
        self.control.handoff("human", note=a.value or a.target or "")
        timeout = _timeout_seconds(a)
        _, note = self.control.wait_agent(timeout=timeout)
        return Observation(kind="cooperate", text=note or a.value or "",
                           meta={"decision": "done"})

    def execute(self, a: Action) -> Observation:
        handlers = {
            "request_help": self._request_help,
            "borrow_confirm": self._borrow_confirm,
            "cooperate": self._cooperate,
        }
        fn = handlers.get(a.type)
        if fn is None:
            raise ValueError(f"human layer 不支持动作: {a.type}")
        return fn(a)
