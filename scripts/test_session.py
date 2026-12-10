"""有头会话端到端实测：session 逐行 JSON 动作 + 人工裁决门（headless 跑逻辑，headed 为默认入口）。"""
import glob
import json
import os
import subprocess
import sys
import threading
import time

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

WORK = os.path.join(SCRIPTS, "..", ".ucu-session-test")
HRE = os.path.join(WORK, "hre")
failures = []


def check(label, fn):
    try:
        fn()
        print(f"[ OK ] {label}")
    except Exception as e:
        failures.append(label)
        print(f"[FAIL] {label}: {type(e).__name__}: {e}")


def read_line(proc, timeout: float = 20.0) -> str:
    box: dict = {}

    def reader():
        box["line"] = proc.stdout.readline()

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError("session 未在期限内输出")
    if not box.get("line"):
        raise ConnectionError("session stdout 关闭")
    return box["line"]


def send(proc, obj) -> None:
    proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
    proc.stdin.flush()


def wait_req(timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        reqs = glob.glob(os.path.join(HRE, "req_*.json"))
        if reqs:
            return max(reqs, key=os.path.getmtime)
        time.sleep(0.05)
    raise TimeoutError("未等到请求文件")


def main():
    os.makedirs(WORK, exist_ok=True)
    for f in glob.glob(os.path.join(HRE, "*.json")):
        os.remove(f)
    proc = subprocess.Popen(
        [sys.executable, os.path.join(SCRIPTS, "ucu.py"), "session", "--headless", "--workdir", WORK],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        cwd=SCRIPTS,
    )
    try:
        def ready_event():
            ev = json.loads(read_line(proc))
            assert ev["event"] == "ready" and ev["workdir"] == WORK, ev
            assert "hre" in ev, ev
        check("session 就绪事件含 workdir/hre", ready_event)

        def navigate_snapshot():
            send(proc, {"type": "navigate", "target": "data:text/html,<input aria-label='Name'><button>Save</button>"})
            nav = json.loads(read_line(proc))
            assert nav["ok"] and nav["observation"]["kind"] == "text", nav
            send(proc, {"type": "snapshot"})
            snap = json.loads(read_line(proc))
            assert snap["ok"] and len(snap["observation"]["refs"]) >= 2, snap
        check("session 内 navigate + snapshot 往返", navigate_snapshot)

        def borrow_gate_end_to_end():
            send(proc, {"type": "borrow_confirm", "target": "edge", "meta": {"timeout": 10}})
            req_path = wait_req()
            req = json.load(open(req_path, encoding="utf-8"))
            assert req["type"] == "borrow_confirm", req
            with open(os.path.join(HRE, f"res_{req['id']}.json"), "w", encoding="utf-8") as f:
                json.dump({"id": req["id"], "decision": "approve", "text": ""}, f, ensure_ascii=False)
            resp = json.loads(read_line(proc))
            assert resp["ok"] and "granted" in resp["observation"]["text"], resp
        check("session 内 borrow_confirm 阻塞 + 人工应答放行", borrow_gate_end_to_end)

        def stderr_prompt_and_quit():
            send(proc, {"type": "request_help", "value": "验证码", "meta": {"timeout": 0.5}})
            resp = json.loads(read_line(proc))
            assert resp["ok"] is False and "TimeoutError" in resp["error"], resp
            proc.stdin.write("quit\n")  # 裸行退出，不是 JSON
            proc.stdin.flush()
            proc.wait(timeout=15)
            err = proc.stderr.read()
            assert "人工裁决待处理" in err and "ucu answer" in err, err
        check("stderr 有应答提示 + quit 退出", stderr_prompt_and_quit)
    finally:
        if proc.poll() is None:
            proc.kill()
    print(f"\n结果: {4-len(failures)} 通过, {len(failures)} 失败")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
