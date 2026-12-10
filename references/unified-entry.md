# 统一 GUI 入口：分工与并入的更好做法

本机并存多套 GUI 自动化实现。约定：**日常 GUI 操作统一走 `unified-computer-use`**，
其余实现只在其明确更强的场景里使用，并且它们的好做法要并入统一入口，而不是各走一套。

## 1. 谁是入口，谁是什么角色

| 实现 | 位置 | 定位 |
|---|---|---|
| `unified-computer-use` | Bohrium / Codex / dsh / WorkBuddy / Hermes 的 skills 根 | **统一入口**：浏览器(bsk) + Windows 桌面(UIA)，一套 Action/Observation 协议 |
| `computer-use` | `D:\Agent\skills\computer-use` | 后台桌面驱动（cua-driver）的**行为参照**，不作为默认入口 |
| `desktop-app-control` | `D:\Agent\.codex\skills` | 桌面操作的**交互纪律**来源（分步、可回退） |
| `browser-automation-cdp` | `<skills>/browser-automation-cdp` | **批量采集落盘**场景可用（JSON/CSV、登录态监控） |
| `playwright` / `playwright-interactive` | `D:\Agent\.codex\skills` | 需要 Playwright 原生 API 的脚本任务 |

## 2. 已并入统一入口的做法

| 来源 | 做法 | 落地位置 |
|---|---|---|
| `computer-use` | 后台驱动、不抢光标与焦点 | 桌面侧优先 UIA 而非模拟鼠标；`hover` 瞬时不保留已记录为限制 |
| `computer-use` | 元素编号点击（SoM / 索引） | VOM 树 `@eN` 引用，全部按引用而非坐标点击 |
| `desktop-app-control` | 一步一动、一步可改 | 变更型动作逐步执行并逐步报告，不整页/整档替换 |
| `desktop-app-control` | 接口优先级：COM/CLI > 界面点击 > 剪贴板 | 硬性规则写入 SKILL.md |
| `desktop-app-control` | 回退成本 ≤ 1 步 | 借用/改写前保留可恢复状态；`effect_state=unknown` 不重放 |
| `browser-automation-cdp` | 采集结果落盘 JSON+CSV、按日期归档 | 采集类任务直接复用其脚本，不另写 |

## 3. 统一入口带来的共享能力

这些能力只有走统一入口才有，其他实现不会自动获得：

1. **导航安全护栏**：`scripts/drivers/guard.py`，任何实现都能 `import` 复用同一名单。
2. **Intent WAL 与不重放语义**：`effect_state=unknown` 时标未知，不自动重试变更动作。
3. **断连自愈**：会话被外部结束后自动重建，业务进度以页面/服务端状态为准。
4. **常驻会话**：跨进程复用同一 Agent Window，只在其中增加标签页。
5. **借用与归还**：把用户已登录的标签页临时移入 Agent Window，用完归还原窗口。

## 4. 判定规则（给所有 agent）

1. 需要操作真实 GUI（点击、填表、导航、读屏）时，先查有没有 `unified-computer-use`；有就用它。
2. 只有以下情况才用别的实现：
   - 需要 Playwright 原生 API 或写测试脚本 → `playwright`；
   - 大批量采集并要求 CSV/JSON 落盘、登录态过期监控 → `browser-automation-cdp`；
   - 需要 COM 精细控制 Office → 走 `desktop-app-control` 里的 COM 路径。
3. 无论用哪个，**导航前都要过一遍护栏判定**（`guard.refusal_reason`），不要各自维护一份黑名单。
4. 任何实现里发现更好的做法，补进本文档第 2 节并落到统一入口，而不是长期并行维护两套行为。

## 5. 护栏的接入方式（其他实现示例）

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / ".bohrium/skills/unified-computer-use/scripts"))
from drivers.guard import refusal_reason, UnsafeNavigationError

reason = refusal_reason(url)
if reason:
    raise UnsafeNavigationError(reason)
```

放行：`UUC_ALLOW_UNSAFE_URL=1`；追加名单：`UUC_BLOCK_HOSTS="a.example,b.test"`。
