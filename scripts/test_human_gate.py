"""真实人工裁决门实测：request/response 文件通道的 approve/deny/done 与超时 fail-closed。exit 0 = 通过。"""
import argparse
import contextlib
import glob
import io
import json
import os
import sys
import threading
import time

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

import ucu
from protocol import Action
from runtime import UnifiedRuntime

WORK = os.path.join(SCRIPTS, "..", ".ucu-human-gate-test")
HRE = os.path.join(WORK, "hre")
failures = []


def check(label, fn):
    try:
        fn()
        print(f"[ OK ] {label}")
    except Exception as e:
        failures.append(label)
        print(f"[FAIL] {label}: {type(e).__name__}: {e}")


def _read_json(path: str, tries: int = 5) -> dict | None:
    for _ in range(tries):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            time.sleep(0.03)
    return None


def wait_req(seen: set, timeout: float = 5.0) -> dict:
    """只认未见过的请求文件，避免残留/半写文件；返回其内容。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for p in glob.glob(os.path.join(HRE, "req_*.json")):
            if p in seen:
                continue
            data = _read_json(p)
            if data is not None:
                seen.add(p)
                return data
        time.sleep(0.05)
    raise TimeoutError("未等到新请求文件")


def write_response(id: str, decision: str, text: str = "") -> None:
    with open(os.path.join(HRE, f"res_{id}.json"), "w", encoding="utf-8") as f:
        json.dump({"id": id, "decision": decision, "text": text}, f, ensure_ascii=False)


def run_with_answer(rt, action: Action, decision: str, text: str = "", seen: set | None = None) -> dict:
    """后台线程执行 gate，主线程应答，返回 {'obs': ...} 或 {'exc': ...}。"""
    seen = seen if seen is not None else set()
    box: dict = {}

    def worker():
        try:
            box["obs"] = rt.execute(action)
        except Exception as e:  # noqa: BLE001 - 捕获后交断言判定
            box["exc"] = e

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    req = wait_req(seen)
    write_response(req["id"], decision, text)
    t.join(10)
    assert not t.is_alive(), "gate 在应答后未返回"
    return box


def main():
    os.makedirs(WORK, exist_ok=True)
    for f in glob.glob(os.path.join(HRE, "*.json")):  # 清残留，保证按 mtime 取最新可复现
        os.remove(f)
    rt = UnifiedRuntime(work_dir=WORK, headless=True)
    seen: set = set()
    try:
        def borrow_approve():
            box = run_with_answer(rt, Action(type="borrow_confirm", target="edge", meta={"timeout": 10}), "approve", seen=seen)
            assert "obs" in box, box
            assert "granted" in box["obs"].text, box["obs"].text
        check("borrow_confirm 人工 approve 后放行", borrow_approve)

        def borrow_deny():
            box = run_with_answer(rt, Action(type="borrow_confirm", target="edge", meta={"timeout": 10}), "deny", seen=seen)
            assert isinstance(box.get("exc"), PermissionError), box
        check("borrow_confirm 人工 deny 后拒绝", borrow_deny)

        def help_approve_text():
            box = run_with_answer(rt, Action(type="request_help", value="登录验证码", meta={"timeout": 10}),
                                  "approve", "我已手动输入验证码", seen=seen)
            obs = box["obs"]
            assert obs.kind == "help" and obs.text == "我已手动输入验证码", obs
            assert obs.meta["decision"] == "approve" and obs.meta["id"], obs.meta
        check("request_help approve 带回人工说明", help_approve_text)

        def gate_timeout():
            try:
                rt.execute(Action(type="borrow_confirm", target="edge", meta={"timeout": 0.3}))
                raise AssertionError("未超时 fail-closed")
            except TimeoutError as e:
                assert "answer" in str(e) and "id=" in str(e), str(e)
        check("无人工响应时超时 fail-closed", gate_timeout)

        def answer_cli_writes_file():
            rid = "cli-123"
            args = argparse.Namespace(workdir=WORK, id=rid, decision="approve", text="cli-ok")
            with contextlib.redirect_stdout(io.StringIO()):
                code = ucu._cmd_answer(args)
            assert code == 0
            data = json.load(open(os.path.join(HRE, f"res_{rid}.json"), encoding="utf-8"))
            assert data == {"id": rid, "decision": "approve", "text": "cli-ok"}, data
        check("ucu answer CLI 写响应文件", answer_cli_writes_file)
    finally:
        rt.close()
    print(f"\n结果: {5-len(failures)} 通过, {len(failures)} 失败")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
