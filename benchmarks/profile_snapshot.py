"""快照分阶段剖析；批量句柄策略是测试原型，不写回生产代码。"""
from __future__ import annotations

import hashlib
import json
import statistics
import subprocess
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from run_benchmark import FIXTURE_URL, OUT, WORK, PAGE_SHA256, free_port, wait_cdp
from drivers.browser import _SELECTOR, find_browser
from protocol import Action
from runtime import UnifiedRuntime


def timed(bucket: dict[str, float], name: str, fn):
    start = time.perf_counter_ns()
    value = fn()
    bucket[name] += (time.perf_counter_ns() - start) / 1_000_000
    return value


def profile_strategy(rt: UnifiedRuntime, strategy: str, repeats: int = 15):
    per_sample = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        parts = defaultdict(float)
        start_clear = time.perf_counter_ns()
        rt.browser._clear_refs()
        parts["dispose_previous"] = (time.perf_counter_ns() - start_clear) / 1_000_000
        locator = rt.browser._page.locator(_SELECTOR)
        refs = []
        if strategy == "nth":
            count = timed(parts, "count", locator.count)
            handles = (locator.nth(i) for i in range(count))
            for indexed in handles:
                el = timed(parts, "acquire_each", indexed.element_handle)
                visible = timed(parts, "is_visible", el.is_visible)
                if visible:
                    timed(parts, "metadata_each", lambda: el.evaluate("e=>({tag:e.tagName,name:e.innerText||e.getAttribute('aria-label')||''})"))
                    refs.append(el)
                else:
                    timed(parts, "dispose_unused", el.dispose)
                if len(refs) == 40:
                    break
        elif strategy == "batch":
            handles = timed(parts, "acquire_batch", locator.element_handles)
            for index, el in enumerate(handles):
                if len(refs) == 40:
                    timed(parts, "dispose_unused", el.dispose)
                    continue
                visible = timed(parts, "is_visible", el.is_visible)
                if visible:
                    timed(parts, "metadata_each", lambda: el.evaluate("e=>({tag:e.tagName,name:e.innerText||e.getAttribute('aria-label')||''})"))
                    refs.append(el)
                else:
                    timed(parts, "dispose_unused", el.dispose)
        else:
            raise ValueError(strategy)
        assert len(refs) == 40, len(refs)
        rt.browser._ref_elements = refs
        parts["total"] = (time.perf_counter_ns() - start) / 1_000_000
        per_sample.append(parts)
    return {name: {"median_ms": round(statistics.median([s[name] for s in per_sample]), 3),
                   "mean_ms": round(statistics.mean([s[name] for s in per_sample]), 3)}
            for name in per_sample[0]}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    port = free_port()
    profile = WORK / f"profile-cdp-{uuid.uuid4().hex}"
    profile.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen([
        find_browser(), f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check", "about:blank",
    ])
    rt = None
    try:
        wait_cdp(port, process)
        rt = UnifiedRuntime(str(WORK / "profile-runtime"), headless=False,
                            cdp_url=f"http://127.0.0.1:{port}")
        assert rt.execute(Action(type="navigate", target=FIXTURE_URL)).text == "ucu-perf-fixture"
        actual = []
        for _ in range(15):
            start = time.perf_counter_ns()
            observation = rt.execute(Action(type="snapshot"))
            elapsed = (time.perf_counter_ns() - start) / 1_000_000
            assert len(observation.refs) == 40
            actual.append(elapsed)
        nth = profile_strategy(rt, "nth")
        batch = profile_strategy(rt, "batch")
        result = {
            "fixture_sha256": PAGE_SHA256,
            "mode": "headed CDP, direct in-process action",
            "repeats": 15,
            "production_snapshot_ms": {
                "median": round(statistics.median(actual), 3),
                "mean": round(statistics.mean(actual), 3),
                "samples": [round(x, 3) for x in actual],
            },
            "profile_prototypes": {"nth_each": nth, "batch_once": batch},
            "note": "batch_once 仅诊断原型，没有提交到生产代码；计时不构造完整 Ref 文本。",
        }
        path = OUT / "snapshot-profile.json"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(path.read_text(encoding="utf-8"))
    finally:
        if rt is not None:
            rt.close()
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


if __name__ == "__main__":
    main()
