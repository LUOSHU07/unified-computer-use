# 原地借用（in-place borrow）需求：在用户窗口操作标签，不移动、不新建窗口

日期：2026-12-11　面向：bsk / BrowserSkill 团队

## 1. 背景

unified-computer-use 的产品定位是「有头、借用登录态、可随时人机协作」。用户的核心预期是：

> agent 借用我的登录态页面干活时，应该**在我的窗口里直接操作**（新拉一个标签页也行），而不是把我的标签「搬走」、再**新建一个 Agent Window**。

## 2. 现状（bsk 0.6.0，实测）

当前的借用模型是「移入式」：

```
session start → 新建 Agent Window（独立 window_id）
tab borrow    → 把用户标签从用户窗口「移入」Agent Window
操作           → 在 Agent Window 内执行
tab return    → 移回用户窗口
```

实测证据（本机）：

| 命令 | 结果 |
|---|---|
| `cooperate enable --tab-id <用户标签>` | `permission_denied: Cooperation requires an owned tab` |
| `navigate --tab-id <用户标签> <url>` | `permission_denied: Actions require an owned task tab; borrow user tabs explicitly` |

即：所有动作命令（navigate/step 等）都强制要求「owned task tab」，而 owned tab 只能通过 `tab borrow` 获得，borrow 的语义就是「移入 Agent Window」。

## 3. 期望

新增一种**原地借用**（in-place borrow / shared-user-tab）模式：

- 会话动作**直接在用户窗口的目标标签上执行**，不移动标签、不新建 Agent Window；
- 仍需用户**点一次确认**（复用现有 borrow 弹窗即可，只是「确认」不触发「搬家」）；
- 结束/断联时标签**留在原地**，无「归还」步骤；
- 保留现有安全保证：`--expect` 动作前验证、`effect_state=none` 不重放、控制上下文（cooperate sync）。

## 4. 现有两条通道的边界（为什么这不是重复）

bsk 生态已有两条操作通道，但都**不满足**「原地 + 登录态 + 页面 DOM 语义」的组合：

| 通道 | 原地（零新窗口/零搬运） | 页面 DOM 语义（@eN 引用/读表/typed 填表） |
|---|---|---|
| `computer_use`（cua-driver，桌面 UIA） | ✅ 是 | ❌ 官方定位 desktop-only，只操作浏览器 chrome（地址栏/权限弹窗/扩展面板），**不碰页面内容** |
| `bsk borrow`（批量） | ❌ 否，搬运到 Agent Window | ✅ 是，完整 VOM/@eN |

因此「原地借用」= **`computer_use` 的「原地」× `bsk borrow` 的「DOM 语义」** 的合体，是一条现有通道都不覆盖的新模式，不是重复实现。

## 5. 技术路径建议（供 bsk 侧评估）

1. **复用现有 `--tab-id` 通道**：`navigate`/`step` 已支持 `--tab-id`，当前被「owned task tab」检查拦截。可新增一种「用户标签授权」——用户在弹窗确认后，把该 `tab_id` 纳入会话的「原地操作白名单」，动作直接作用其上，无需移入 Agent Window。
2. **cooperate 的 `--tab-id` 绑定放宽**：当前 `cooperate enable --tab-id <用户标签>` 报「requires an owned tab」，可让它在「用户点确认」后直接绑定用户标签为 task tab（原地）。
3. 影响面：borrow/return 的「移动」语义、`original_window_id`/`original_index` 归还逻辑、`scope=user→agent` 的切换，在「原地模式」下都变成「不改动」。

## 6. 权衡（已在产品侧确认）

- **原地 = agent 直接在用户窗口操作**，失去「Agent Window 隔离」——agent 的导航/标签管理会直接影响用户窗口。这是用户主动选择的取舍（体验自然 > 隔离），但需要在弹窗确认文案里明确告知「agent 将直接在你的窗口操作」。
- 现有「移入式借用」作为安全默认保留；「原地借用」作为可选模式，由调用方显式指定。

## 7. 现状能做的缓解

在 bsk 支持「原地借用」之前，`UUC_BSK_KEEP_SESSION=1`（默认）已保证 Agent Window **只建一次、跨调用复用**，即「新建窗口」只发生在第一次会话建立时，之后不再新增。
