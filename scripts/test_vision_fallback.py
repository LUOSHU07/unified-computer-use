"""视觉兜底实测：observe 结构化优先、结构化不足时截图兜底。exit 0 = 全部通过。"""
import os
import sys
from urllib.parse import quote

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)

from protocol import Action
from runtime import UnifiedRuntime

WORK = os.path.join(SCRIPTS, "..", ".ucu-vision-fallback-test")
failures = []


def data_url(html: str) -> str:
    return "data:text/html," + quote(html)


PAGE_FORM = data_url("<title>form</title><input aria-label='Name'><button>Submit</button>")
PAGE_CANVAS = data_url(
    "<title>canvas</title><canvas id='c' style='position:fixed;inset:0;width:100vw;height:100vh'></canvas>"
)
PAGE_TEXT = data_url("<title>text</title><p>Just some text, nothing clickable.</p>")


def check(label, fn):
    try:
        fn()
        print(f"[ OK ] {label}")
    except Exception as e:
        failures.append(label)
        print(f"[FAIL] {label}: {type(e).__name__}: {e}")


def is_png(path: str) -> bool:
    with open(path, "rb") as f:
        return f.read(8) == b"\x89PNG\r\n\x1a\n"


def expect_vision(obs, reason, label):
    assert obs.kind == "screenshot", f"{label}: kind={obs.kind}"
    assert obs.meta["observation_source"] == "vision", f"{label}: {obs.meta}"
    assert obs.meta["needs_vision"] is True, f"{label}: {obs.meta}"
    assert obs.meta["decision_reason"] == reason, f"{label}: {obs.meta}"
    assert obs.refs == [], f"{label}: 视觉兜底不应产出结构化引用"
    assert obs.artifact and os.path.isfile(obs.artifact), f"{label}: artifact 缺失"
    assert is_png(obs.artifact), f"{label}: 截图不是有效 PNG"
    assert os.path.getsize(obs.artifact) > 500, f"{label}: 截图文件过小"


def main():
    os.makedirs(WORK, exist_ok=True)
    rt = UnifiedRuntime(work_dir=WORK, headless=True)
    try:
        # 1. 结构化优先：表单页应返回结构化引用，不截图。
        def structured_priority():
            rt.execute(Action(type="navigate", target=PAGE_FORM))
            obs = rt.execute(Action(type="observe"))
            assert obs.kind == "snapshot", obs.kind
            assert len(obs.refs) >= 2, f"refs={len(obs.refs)}"
            assert obs.meta["observation_source"] == "structured", obs.meta
            assert obs.meta["needs_vision"] is False, obs.meta
            assert obs.artifact is None, obs.artifact
            assert obs.meta["structured_stats"]["visible_interactives"] >= 2
        check("表单页 observe 走结构化，不截图", structured_priority)

        # 2. canvas 主导页：结构化不足 → 截图兜底（canvas_dominated）。
        def canvas_fallback():
            rt.execute(Action(type="navigate", target=PAGE_CANVAS))
            obs = rt.execute(Action(type="observe"))
            stats = obs.meta["structured_stats"]
            assert stats["canvas_count"] >= 1 and stats["visible_interactives"] == 0
            expect_vision(obs, "canvas_dominated", "canvas")
        check("canvas 页 observe 截图兜底 canvas_dominated", canvas_fallback)

        # 3. 无交互元素页：截图兜底（no_interactive_elements）。
        def no_interactive_fallback():
            rt.execute(Action(type="navigate", target=PAGE_TEXT))
            obs = rt.execute(Action(type="observe"))
            assert obs.meta["structured_stats"]["visible_interactives"] == 0
            expect_vision(obs, "no_interactive_elements", "text")
        check("纯文本页 observe 截图兜底 no_interactive_elements", no_interactive_fallback)

        # 4. force_vision 覆盖：即使有可交互元素也强制走视觉。
        def force_vision():
            rt.execute(Action(type="navigate", target=PAGE_FORM))
            obs = rt.execute(Action(type="observe", meta={"force_vision": True}))
            expect_vision(obs, "force_vision", "force")
        check("force_vision 覆盖结构化判定", force_vision)

        # 5. 视觉兜底后旧结构化引用必须失效，不能复用 @eN。
        def refs_cleared_after_fallback():
            rt.execute(Action(type="navigate", target=PAGE_FORM))
            snap = rt.execute(Action(type="snapshot"))
            assert snap.refs, "snapshot 应产出引用"
            rt.execute(Action(type="observe", meta={"force_vision": True}))
            try:
                rt.execute(Action(type="click", target="@e1"))
                raise AssertionError("视觉兜底后旧 @eN 仍可用")
            except ValueError as e:
                assert "重新 snapshot" in str(e), str(e)
        check("视觉兜底后旧结构化引用失效", refs_cleared_after_fallback)
    finally:
        rt.close()
    print(f"\n结果: {5-len(failures)} 通过, {len(failures)} 失败")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
