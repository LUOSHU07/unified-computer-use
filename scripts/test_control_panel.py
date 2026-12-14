"""控制面板（control_panel）纯逻辑测试。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from control_panel import display_state, toggle_target  # noqa: E402


def test_toggle_human_returns_agent():
    """human 控制时点按钮 → 交还 agent。"""
    assert toggle_target("human") == "agent"


def test_toggle_agent_takes_human():
    """agent 控制时点按钮 → 接管。"""
    assert toggle_target("agent") == "human"


def test_toggle_unknown_fails_closed_to_human():
    """未知状态视为 agent（默认），点按钮 → 接管，不猜测。"""
    assert toggle_target("") == "human"


def test_display_human_state():
    text, fg, btn, bg = display_state("human")
    assert "你" in text and "控制" in text
    assert btn == "交还 Agent"


def test_display_agent_state():
    text, fg, btn, bg = display_state("agent")
    assert "Agent" in text
    assert btn == "我来接管"
