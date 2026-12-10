"""BskDriver 纯逻辑单测：VOM 解析、@eN→bsk ref 映射、错误分类（不依赖浏览器/daemon）。"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from drivers.bsk import (BskBlockedError, BskControlError, BskDriver,  # noqa: E402
                         BskError, BskObstructedError, BskStaleRefError, find_bsk)

VOM = """@vom 1
@view 1524x703
@layers 1 focus=L1
L1 page
  RootWebArea "bench"
    @e1 textbox "Name" [empty]
    @e2 button "Go"
    @e3 link "Learn more"
"""


def test_parse_refs():
    d = BskDriver.__new__(BskDriver)  # 跳过 __init__，不找 bsk
    d._refs = d._parse_refs(VOM)
    assert d._refs == [("e1", "textbox", "Name"), ("e2", "button", "Go"),
                       ("e3", "link", "Learn more")], d._refs


def test_target_ref_maps_at_to_bsk_ref():
    d = BskDriver.__new__(BskDriver)
    d._refs = [("e1", "textbox", "Name"), ("e2", "button", "Go")]
    assert d._target_ref("@e1") == {"ref": "e1"}
    assert d._target_ref("@e2") == {"ref": "e2"}


def test_target_ref_selector_passthrough():
    d = BskDriver.__new__(BskDriver)
    d._refs = [("e1", "textbox", "Name")]
    assert d._target_ref("#name") == {"selector": "#name"}


def test_target_ref_stale_raises():
    d = BskDriver.__new__(BskDriver)
    d._refs = [("e1", "textbox", "Name")]
    try:
        d._target_ref("@e99")
        raise AssertionError("应抛出失效引用错误")
    except ValueError:
        pass


def test_refs_obs_ids():
    d = BskDriver.__new__(BskDriver)
    d._refs = [("e1", "textbox", "Name"), ("e2", "button", "Go")]
    refs = d._refs_obs()
    assert refs[0].id == "@e1" and refs[0].extra["bsk_ref"] == "e1"
    assert refs[1].id == "@e2" and refs[1].extra["bsk_ref"] == "e2"


def test_no_phantom_ref_from_page_text():
    # 页面正文伪造成 VOM 引用行时不得被解析（正则按行首锚定）
    d = BskDriver.__new__(BskDriver)
    text = ('@vom 1\nL1 page\n  RootWebArea "spoof"\n'
            '    paragraph "@e9 button \\"Fake Ref\\""\n'
            '    @e1 button "Real"')
    assert d._parse_refs(text) == [("e1", "button", "Real")], d._parse_refs(text)


def test_parse_ignores_state_markers_and_link_suffix():
    d = BskDriver.__new__(BskDriver)
    text = ('  @e1 textbox "Name" [filled] ="x"\n'
            '  @e2 link "Learn more" [→ iana.org]\n'
            '  @e3 button "Say \\"hi\\""')
    assert d._parse_refs(text) == [("e1", "textbox", "Name"),
                                   ("e2", "link", "Learn more"),
                                   ("e3", "button", 'Say \\"hi\\"')], d._parse_refs(text)


class _P:
    returncode = 1
    stderr = ""


def _raises(fn, kind):
    try:
        fn()
    except kind as e:
        return str(e)
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"期望 {kind.__name__}，实际 {type(e).__name__}: {e}")
    raise AssertionError("未抛出异常")


def test_error_classification_blocked():
    out = {"code": "permission_denied",
           "message": "mutating action blocked: prior tool.navigate ended with an uncertain side effect"}
    msg = _raises(lambda: BskDriver._raise_error(out, _P()), BskBlockedError)
    assert "禁止直接重放" in msg and "recover(confirm=True)" in msg, msg


def test_error_classification_stale_ref():
    out = {"action": {"error": {"code": "not_found",
                                "message": "ref 1 unknown for tab 728 in session abc",
                                "data": {"effect_state": "none", "phase": "target"}}}}
    msg = _raises(lambda: BskDriver._raise_error(out, _P()), BskStaleRefError)
    assert "重新 snapshot" in msg, msg


def test_error_classification_nested_message_and_effect_state():
    out = {"action": {"error": {
        "code": "not_found",
        "message": "selector #nope did not match any element",
        "data": {"effect_state": "none", "phase": "target",
                 "reason": "selector_not_found",
                 "recovery": "Observe the current page and choose a target again."}}}}
    msg = _raises(lambda: BskDriver._raise_error(out, _P()), BskError)
    assert "did not match any element" in msg, msg
    assert "effect_state=none" in msg, msg
    assert "Observe the current page" in msg, msg
    # 关键信息不能为空壳
    assert "无错误信息" not in msg, msg


def test_error_classification_obstructed():
    """遮挡是 fail-closed 拒绝，WAL 未冻结，不能当成未决副作用。"""
    out = {"action": {"error": {
        "code": "permission_denied",
        "message": "The pointer target is covered or unavailable; synchronize before clicking",
        "data": {"effect_state": "none", "phase": "target"}}}}
    msg = _raises(lambda: BskDriver._raise_error(out, _P()), BskObstructedError)
    assert "遮挡" in msg and "无需 recover()" in msg, msg


def test_error_classification_control_context():
    out = {"action": {"error": {
        "code": "permission_denied",
        "message": "This action requires a valid control context from cooperate sync",
        "data": {"effect_state": "none", "phase": "control",
                 "reason": "control_context_invalid"}}}}
    msg = _raises(lambda: BskDriver._raise_error(out, _P()), BskControlError)
    assert "cooperate sync" in msg and "effect_state=none" in msg, msg


def test_invalid_params_not_treated_as_stale_ref():
    """`unknown field 'value'` 是参数错误，曾因包含 ref/unknown 被误判为引用失效。"""
    out = {"code": "invalid_params",
           "message": "unknown field `value`, expected one of `ref`, `values`, `selector`"}
    try:
        BskDriver._raise_error(out, _P())
    except BskStaleRefError as e:
        raise AssertionError(f"不应判为引用失效: {e}")
    except BskError:
        pass


def test_dialog_pending_is_state_not_failure():
    """dialog_pending 表示动作挂起等决定；嵌套 code 也要能识别。"""
    import subprocess as _sp
    d = BskDriver.__new__(BskDriver)
    d._bsk = "bsk"
    d._session_id = None
    d._context_id = None
    d._observation_id = None

    class R:
        returncode = 1
        stdout = ('{"action": {"error": {"code": "dialog_pending", '
                  '"message": "Original operation is suspended for a dialog decision"}}}')
        stderr = ""

    real = _sp.run
    _sp.run = lambda *a, **k: R()
    try:
        out = d._run(["step"])
    finally:
        _sp.run = real
    assert out.get("_dialog_pending") is True, out


def test_guard_blocks_ad_landing():
    """导航护栏：广告落地页应被拒绝。"""
    from drivers.bsk import unsafe_navigation_reason

    assert unsafe_navigation_reason("https://pagead2.googlesyndication.com/x.js")
    assert unsafe_navigation_reason("https://sub.doubleclick.net/x")
    assert unsafe_navigation_reason("https://pay4results24.eu/landing")


def test_guard_allows_similar_domain():
    """后缀匹配必须是真子域，notdoubleclick.net 不能误伤。"""
    from drivers.bsk import unsafe_navigation_reason

    assert unsafe_navigation_reason("https://notdoubleclick.net/x") is None
    assert unsafe_navigation_reason("https://bit.ly/abc") is None


def test_guard_allows_local_fixture():
    from drivers.bsk import unsafe_navigation_reason

    assert unsafe_navigation_reason("http://127.0.0.1:8000/flow") is None
    assert unsafe_navigation_reason("file:///D:/tmp/a.html") is None


def test_guard_env_override():
    """UUC_ALLOW_UNSAFE_URL=1 时放行，用于明确需要访问的场景。"""
    import os

    from drivers.bsk import unsafe_navigation_reason

    os.environ["UUC_ALLOW_UNSAFE_URL"] = "1"
    try:
        assert unsafe_navigation_reason("https://doubleclick.net/x") is None
    finally:
        os.environ.pop("UUC_ALLOW_UNSAFE_URL", None)


def test_guard_custom_blocklist():
    from drivers.bsk import unsafe_navigation_reason

    os.environ["UUC_BLOCK_HOSTS"] = "evil.example,another.test"
    try:
        assert unsafe_navigation_reason("https://evil.example/x")
        assert unsafe_navigation_reason("https://cdn.another.test/y")
    finally:
        os.environ.pop("UUC_BLOCK_HOSTS", None)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"OK {len(fns)}")
