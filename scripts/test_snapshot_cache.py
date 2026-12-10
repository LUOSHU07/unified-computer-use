"""快照缓存实测：meta.cache=true 时页面可动作树未变只回版本标记，省 token。exit 0 = 通过。"""
import json
import os
import sys
from urllib.parse import quote

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

from protocol import Action, observation_to_dict
from runtime import UnifiedRuntime

WORK = os.path.join(SCRIPTS, "..", ".ucu-snapshot-cache-test")
failures = []


def data_url(html: str) -> str:
    return "data:text/html," + quote(html)


# 点击 Add 会向页面追加一个新 button，用于触发可动作树变化。
PAGE_MUTATE = data_url(
    "<title>mutate</title>"
    "<input id='name' aria-label='Name'>"
    "<button id='add' onclick=\"var b=document.createElement('button');"
    "b.textContent='New';document.body.appendChild(b)\">Add</button>"
)
PAGE_OTHER = data_url("<title>other</title><a href='/x'>Home</a>")


def size(obs) -> int:
    return len(json.dumps(observation_to_dict(obs), ensure_ascii=False))


def check(label, fn):
    try:
        fn()
        print(f"[ OK ] {label}")
    except Exception as e:
        failures.append(label)
        print(f"[FAIL] {label}: {type(e).__name__}: {e}")


def main():
    os.makedirs(WORK, exist_ok=True)
    rt = UnifiedRuntime(work_dir=WORK, headless=True)
    try:
        # 1. 首次全量，二次未变只回标记。
        def full_then_unchanged():
            rt.execute(Action(type="navigate", target=PAGE_MUTATE))
            s1 = rt.execute(Action(type="snapshot", meta={"cache": True}))
            assert s1.meta["unchanged"] is False, s1.meta
            assert len(s1.refs) == 2, len(s1.refs)
            v1 = s1.meta["version"]
            s2 = rt.execute(Action(type="snapshot", meta={"cache": True}))
            assert s2.meta["unchanged"] is True, s2.meta
            assert s2.meta["version"] == v1, (v1, s2.meta["version"])
            assert s2.refs == [] and s2.text == "", s2
            assert s2.meta["count"] == 2, s2.meta
            print(f"    全量 {size(s1)} chars vs 未变 {size(s2)} chars")
        check("首次全量、二次未变只回标记", full_then_unchanged)

        # 2. 未变响应后 @eN 仍可解析（引用从缓存恢复）。
        def refs_still_usable():
            rt.execute(Action(type="navigate", target=PAGE_MUTATE))
            rt.execute(Action(type="snapshot", meta={"cache": True}))
            rt.execute(Action(type="snapshot", meta={"cache": True}))  # unchanged
            rt.execute(Action(type="fill", target="@e1", value="abc"))
            assert rt.execute(Action(type="read", target="@e1")).text == "abc"
        check("未变响应后 @eN 仍可解析", refs_still_usable)

        # 3. DOM 变化（点击追加按钮）→ 版本变化、全量返回。
        def mutation_changes_version():
            rt.execute(Action(type="navigate", target=PAGE_MUTATE))
            s1 = rt.execute(Action(type="snapshot", meta={"cache": True}))
            v1 = s1.meta["version"]
            rt.execute(Action(type="click", target="@e2"))  # 点 Add，追加一个 button
            s2 = rt.execute(Action(type="snapshot", meta={"cache": True}))
            assert s2.meta["unchanged"] is False, s2.meta
            assert s2.meta["version"] != v1, (v1, s2.meta["version"])
            assert len(s2.refs) == 3, [r.name for r in s2.refs]
        check("点击追加元素后版本变化、全量返回", mutation_changes_version)

        # 4. 导航后缓存失效，强制全量。
        def navigate_clears_cache():
            rt.execute(Action(type="navigate", target=PAGE_MUTATE))
            rt.execute(Action(type="snapshot", meta={"cache": True}))
            rt.execute(Action(type="navigate", target=PAGE_OTHER))
            s = rt.execute(Action(type="snapshot", meta={"cache": True}))
            assert s.meta["unchanged"] is False, s.meta
            assert len(s.refs) == 1, len(s.refs)
        check("导航后缓存失效、全量返回", navigate_clears_cache)

        # 5. 默认（不带 cache）每次都全量。
        def default_no_cache_full():
            rt.execute(Action(type="navigate", target=PAGE_MUTATE))
            a = rt.execute(Action(type="snapshot"))
            b = rt.execute(Action(type="snapshot"))
            assert len(a.refs) == 2 and len(b.refs) == 2, (len(a.refs), len(b.refs))
            assert a.meta["unchanged"] is False and b.meta["unchanged"] is False
        check("默认不带 cache 每次全量", default_no_cache_full)
    finally:
        rt.close()
    print(f"\n结果: {5-len(failures)} 通过, {len(failures)} 失败")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
