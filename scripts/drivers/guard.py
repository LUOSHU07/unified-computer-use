"""跨 agent 共享的导航安全护栏（零依赖，可被任意实现 import）。

用途：在把导航动作下发到浏览器之前，判断目标是否属于广告/引流域或自定义拦截名单。
只判断"导航目标"，不做资源过滤——资源过滤交给浏览器扩展或 DNS 层。

用法：
    from drivers.guard import refusal_reason, assert_safe, UnsafeNavigationError

    reason = refusal_reason(url)
    if reason:
        raise UnsafeNavigationError(reason)
    # 或直接 assert_safe(url)

放行开关：环境变量 UUC_ALLOW_UNSAFE_URL=1
追加名单：环境变量 UUC_BLOCK_HOSTS="a.example,b.test"
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

# 广告投放/引流域：导航到这些域几乎只可能是被诱导（恶意广告、假下载页、跳转链）。
# 后缀匹配，要求是真子域，避免 notdoubleclick.net 这类误伤。
UNSAFE_HOST_SUFFIXES: tuple[str, ...] = (
    # 广告投放
    "googlesyndication.com",
    "doubleclick.net",
    "adservice.google.com",
    "adnxs.com",
    "taboola.com",
    "outbrain.com",
    "popads.net",
    "popcash.net",
    "propellerads.com",
    "onclickads.net",
    "clickadu.com",
    "revcontent.com",
    "zedo.com",
    "trafficjunky.com",
    # 引域/假下载站
    "pay4results24.eu",
    "adf.ly",
    "shorte.st",
    "linkvertise.com",
)


class UnsafeNavigationError(RuntimeError):
    """导航目标命中安全护栏，动作未下发。"""


def host_of(url: str) -> str:
    """取 URL 主机名（小写、去尾点）；非法 URL 返回空串。"""
    try:
        return (urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _extra_hosts() -> list[str]:
    raw = os.environ.get("UUC_BLOCK_HOSTS", "")
    return [x.strip().lower() for x in raw.split(",") if x.strip()]


def refusal_reason(url: str) -> str | None:
    """返回拒绝原因；None 表示可以导航。"""
    if os.environ.get("UUC_ALLOW_UNSAFE_URL") == "1":
        return None
    host = host_of(url)
    if not host:
        return None
    for suffix in (*UNSAFE_HOST_SUFFIXES, *_extra_hosts()):
        if host == suffix or host.endswith("." + suffix):
            return (f"导航目标 {host} 属于广告/引流域（命中 {suffix}），拒绝执行。"
                    f"如确需访问，设 UUC_ALLOW_UNSAFE_URL=1 或调整 UUC_BLOCK_HOSTS。")
    return None


def assert_safe(url: str) -> None:
    """命中护栏时抛 UnsafeNavigationError。"""
    reason = refusal_reason(url)
    if reason:
        raise UnsafeNavigationError(reason)
