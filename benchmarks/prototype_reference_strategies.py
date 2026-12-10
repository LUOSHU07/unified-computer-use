"""文献启发的短 ID/Locator 快照原型，与当前句柄方案同场比较；不写回生产代码。"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
import subprocess
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from run_benchmark import FIXTURE_URL, OUT, PAGE_SHA256, WORK, free_port, wait_cdp
from drivers.browser import _SELECTOR, find_browser
from protocol import Action, Ref
from runtime import UnifiedRuntime

REPEATS = 15
SAMPLES = defaultdict(list)


def p95(values):
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def summarize(values):
    return {"n": len(values), "median_ms": round(statistics.median(values), 3),
            "p95_ms": round(p95(values), 3), "mean_ms": round(statistics.mean(values), 3),
            "min_ms": round(min(values), 3), "max_ms": round(max(values), 3)}


def measure(name, fn):
    start = time.perf_counter_ns()
    result = fn()
    elapsed = (time.perf_counter_ns() - start) / 1_000_000
    SAMPLES[name].append(elapsed)
    return result


def current_strategy(rt):
    observation = measure("current_snapshot", lambda: rt.execute(Action(type="snapshot")))
    assert len(observation.refs) == 40
    measure("current_fill", lambda: rt.execute(Action(type="fill", target="@e1", value="prototype")))
    assert rt.execute(Action(type="read", target="@e1")).text == "prototype"
    measure("current_click", lambda: rt.execute(Action(type="click", target="@e2")))


def batch_handle_strategy(rt):
    def snapshot():
        page = rt.browser._page
        rt.browser._clear_refs()
        refs = []
        handles = page.locator(_SELECTOR).element_handles()
        for element in handles:
            if len(refs) >= 40:
                element.dispose()
                continue
            if not element.is_visible():
                element.dispose()
                continue
            info = element.evaluate("e=>({tag:e.tagName.toLowerCase(),name:e.innerText||e.getAttribute('aria-label')||'',role:e.getAttribute('role')||''})")
            rt.browser._ref_elements.append(element)
            refs.append(Ref(id=f"@e{len(refs)+1}", kind=info["role"] or info["tag"], name=info["name"]))
        return refs
    assert len(measure("batch_snapshot", snapshot)) == 40
    measure("batch_fill", lambda: rt.execute(Action(type="fill", target="@e1", value="prototype")))
    assert rt.execute(Action(type="read", target="@e1")).text == "prototype"
    measure("batch_click", lambda: rt.execute(Action(type="click", target="@e2")))


def marker_snapshot(page, token):
    result = page.evaluate("""({selector, token}) => {
        document.querySelectorAll('[data-ucu-perf-ref]').forEach(e => e.removeAttribute('data-ucu-perf-ref'));
        const selected = Array.from(document.querySelectorAll(selector)).filter(e => {
            const r = e.getBoundingClientRect();
            return r.width > 0 && r.height > 0 && window.getComputedStyle(e).visibility !== 'hidden';
        }).slice(0, 40);
        return selected.map((e, index) => {
            const id = `${token}-${index+1}`;
            e.setAttribute('data-ucu-perf-ref', id);
            return {id, dom_id:e.id, tag:e.tagName.toLowerCase(), role:e.getAttribute('role')||'',
                    name:(e.getAttribute('aria-label')||e.innerText||e.placeholder||e.getAttribute('name')||'').trim().slice(0,40)};
        });
    }""", {"selector": _SELECTOR, "token": token})
    return [Ref(id=f"@e{i+1}", kind=item["role"] or item["tag"], name=item["name"],
                extra={"locator": f'[data-ucu-perf-ref="{item["id"]}"]',
                       "dom_id": item["dom_id"]}) for i, item in enumerate(result)]


def marker_strategy(rt, index):
    page = rt.browser._page
    rt.browser._clear_refs()
    token = f"bench-{index}"
    refs = measure("marker_snapshot", lambda: marker_snapshot(page, token))
    assert len(refs) == 40
    input_locator = page.locator(refs[0].extra["locator"])
    button_locator = page.locator(refs[1].extra["locator"])
    measure("marker_fill", lambda: input_locator.fill("prototype"))
    assert input_locator.input_value() == "prototype"
    measure("marker_click", lambda: button_locator.click())


def correctness_probes(rt):
    page = rt.browser._page
    page.set_content("<input id='value'><button id='b0'>B0</button>"
                     "<button id='css-hidden' style='visibility:hidden'>Hidden</button>")
    refs = marker_snapshot(page, "correctness")
    assert len(refs) == 2, [r.extra for r in refs]
    assert {r.extra["dom_id"] for r in refs} == {"value", "b0"}
    # 移动元素后 data-ref 仍指向原节点，不能按 DOM 序号误点其他控件。
    page.evaluate("() => document.body.appendChild(document.querySelector('#value'))")
    page.locator(refs[0].extra["locator"]).fill("after-reorder")
    assert page.locator("#value").input_value() == "after-reorder"
    # 替换原节点后短 ID 消失，必须明确失败而不是退化成 nth-of-type 指向新节点。
    page.evaluate("() => { const old=document.querySelector('#value'); const fresh=document.createElement('input'); fresh.id='value'; fresh.setAttribute('aria-label', 'Bench value'); old.replaceWith(fresh); }")
    try:
        page.locator(refs[0].extra["locator"]).fill("wrong-target", timeout=250)
        raise AssertionError("元素替换后短 ID 仍可点击，发生错误定位")
    except PlaywrightTimeoutError:
        pass
    # 故意重复 ID 时保留 Playwright 严格性，不允许 first() 吞掉歧义。
    page.locator("#value").evaluate("e => e.setAttribute('data-ucu-perf-ref', 'duplicate')")
    page.locator("#b0").evaluate("e => e.setAttribute('data-ucu-perf-ref', 'duplicate')")
    duplicate_locator = page.locator('[data-ucu-perf-ref="duplicate"]')
    assert duplicate_locator.count() == 2
    try:
        duplicate_locator.click(timeout=250)
        raise AssertionError("重复短 ID 未触发严格性错误")
    except PlaywrightTimeoutError:
        raise AssertionError("重复短 ID 应按 strict mode violation 立即报错，而非超时")
    except Exception as exc:
        assert "strict mode violation" in str(exc), str(exc)
    return {"css_visibility_hidden_excluded": True, "dom_reorder_identity": True,
            "element_replacement_rejected": True, "duplicate_id_strictly_rejected": True}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    port = free_port()
    profile = WORK / f"reference-strategy-{uuid.uuid4().hex}"
    profile.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen([
        find_browser(), f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check", "about:blank",
    ])
    rt = None
    try:
        wait_cdp(port, process)
        rt = UnifiedRuntime(str(WORK / "reference-strategy-runtime"), headless=False,
                            cdp_url=f"http://127.0.0.1:{port}")
        assert rt.execute(Action(type="navigate", target=FIXTURE_URL)).text == "ucu-perf-fixture"
        strategies = [("current", current_strategy), ("batch", batch_handle_strategy)]
        for index in range(REPEATS):
            # 三种策略轮换执行，各自都先验证点击计数归零，降低环境漂移差异。
            marker = lambda runtime, i=index: marker_strategy(runtime, i)
            ordered = [*strategies, ("marker", marker)]
            if index % 2:
                ordered.reverse()
            for name, strategy in ordered:
                rt.execute(Action(type="evaluate", value="window.clicks=0"))
                strategy(rt)
                assert rt.execute(Action(type="evaluate", value="window.clicks")).text == "1", (index, name)
        checks = correctness_probes(rt)
        result = {
            "scope": "research prototype only; no production file modified",
            "fixture_sha256": PAGE_SHA256,
            "repeats_per_strategy": REPEATS,
            "summary_ms": {name: summarize(values) for name, values in SAMPLES.items()},
            "raw_samples_ms": dict(SAMPLES),
            "correctness_probes": checks,
            "browser_source_sha256": hashlib.sha256((ROOT.parent / "scripts/drivers/browser.py").read_bytes()).hexdigest(),
            "limitations": ["data-ref 会修改测试 DOM；真实框架的 MutationObserver/样式影响尚未测量。",
                            "静态固定页面，不代表跨站点性能或任务成功率。",
                            "原型没有采用生产 Ref 文本输出和完整错误处理。",
                            "框架复制 data-ref 属性、MutationObserver 失效联动和自动清理尚需专项测试。"],
        }
        path = OUT / "reference-strategy-prototype.json"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result["summary_ms"], ensure_ascii=False, indent=2))
        print(json.dumps(checks, ensure_ascii=False, indent=2))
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
