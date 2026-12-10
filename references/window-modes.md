# 浏览器窗口与页面归属：两种模式与断联处置

面向"agent 到底在哪个窗口里干活"的设计说明。所有结论标注了实测依据；未实测的显式写为未验证。

## 1. 基本事实（实测）

| 事实 | 证据 |
|---|---|
| 一个 bsk 会话对应一个 **Agent Window** | 会话 1 窗口 `728063378`，会话 2 窗口 `728063384`；导航后 Edge 顶层窗口 7→8 |
| `tab create` 在**会话自己的** Agent Window 内开标签，不开新窗口 | 窗口数 7→7，标题由 `Example Domain` 变为 `Example Domain 和另外 1 个页面` |
| `bsk close` 只停会话、交还标签、断开调试器，**不关窗口** | `close --help`；窗口 `728063319` 在 `close --all` 后仍存在，内含被交还为 `user` 的标签 |
| 窗口里只剩被交还标签时会**滞留在浏览器** | 上述窗口含测试页 `http://127.0.0.1:65178/small`，`scope=user` |
| `tab borrow` 把用户标签**移入** Agent Window，且必须用户点确认 | 60.7 s 后返回 `confirmation_timeout`（`effect_state=none`），标签原地未动 |
| `edge://`、`chrome-extension://` 内部页**无法承载**确认弹窗 | 借用 `edge://newtab` 立即返回 `No user tab can display the borrow confirmation`（`confirmation_ui_unavailable`，`effect_state=none`） |
| 确认弹窗需要**可注入且在前台**的用户标签 | 同一 mimo 标签：前台时借用 2.3 s 成功；换成 `edge://newtab` 在前台时同一标签返回 `confirmation_ui_unavailable` |
| 借用成功后标签**移入** Agent Window，归还后**回原窗口** | 借用后 `win 728062562 → 728063583`、`scope user → agent`；`return` 后回到 `728062562`、`scope user`，`returned=true` |
| 借来的页面上可正常观察与读取 | 借用 mimo 页面后 `snapshot` 得到 75 个引用，`document.title` 为「Xiaomi MiMo 开放平台」 |
| `window.close()` **不能**关闭扩展打开的标签页 | 对 agent 标签执行后 `ok=true`，但标签与窗口仍在 |
| 窗口增删要用 **hwnd** 判断，不能看标题 | 标题随活跃标签变化：用户窗口从「mimo 页」变回「新建标签页」曾被误判为新增窗口；用 hwnd 复测 own 模式为零残留 |
| 借用未确认时状态完全不变 | 超时后该标签仍在原窗口 `728062562`，`scope=user` |
| 客户端先超时会**卡住服务端命令队列** | 客户端 23 s 超时杀掉进程后，后续动作报 `session already has an unfinished command` |

## 2. 两种模式

### 常驻会话（默认开启，`UUC_BSK_KEEP_SESSION=1`）

- 原理：`bsk close` 会连 Agent Window 一起关；不关会话，窗口就留在原地被下一次调用复用。
- 实测（跨进程）：两个独立 Python 进程先后 attach，得到**同一会话 `vvao`、同一标签 `728063707`、同一窗口 `hwnd=36313008`**，第二次没有新增窗口。
- 实测（同进程）：同一驱动两次 `navigate` 复用 `hwnd=21302606`。
- 新页面用 `tab create` 在同一窗口内加标签（窗口数不变，标签数增加）。
- 想每次独立窗口：`UUC_BSK_KEEP_SESSION=0`。

### own —— 自有 Agent Window

- 流程：`open <url>` → 在会话窗口内操作 → `close()` 关掉自己开出的标签，窗口随最后一个标签消失。
- 实测：`attach_page` 返回 `mode=own`，窗口 7→8→7，**无残留**（hwnd 判定）。
- 适合：站点无登录态、或用户不想被打扰。

### borrow —— 借用用户标签页（用户选的默认）

- 流程：`session start` → `tab borrow <用户标签>` → **用户在浏览器点允许** → `tab select` → 在借来的页面上观察/操作 → `release_page()` 归还。
- 实测（成功路径）：把目标网页标签切到前台后借用 2.3 s 完成，标签移入 Agent Window（`728062562 → 728063583`，`scope user → agent`），`snapshot` 得到 75 个引用，`release_page()` 归还后回到原窗口与 `user` scope。
- 实测（失败路径）：目标标签不在前台、或目标是 `edge://` 内部页时返回 `confirmation_ui_unavailable`，`effect_state=none`，标签原地未动。
- 适合：需要在用户已登录的页面里操作（内网、后台、多因素登录过的会话）。

## 3. 断联与异常处置

| 情形 | 现象 | 处置 |
|---|---|---|
| 借用确认超时/拒绝 | `confirmation_timeout`，`effect_state=none` | 自动降级 `own`，不阻塞、不重放；调用方从返回值 `reason` 得知 |
| 客户端等待超过 bsk 确认超时 | 客户端被杀，服务端命令仍在跑 → 会话 `session_busy` | 驱动固定让 **客户端超时 = bsk 确认超时 + 30 s**，禁止客户端先超时 |
| daemon 重启或崩溃 | 会话与上下文全部失效；卡死命令一并清除 | 重新 `session start`；本机 Job Object 限制下需 `bsk daemon start --foreground`（Start-Process 拉起） |
| 扩展断连后重连 | `bsk status` 的 `browsers` 消失或 `unresponsive=true` | 前置检查 `browsers` 非空且 `unresponsive=false`，否则不做任何变更动作 |
| 借用期间用户关掉该标签 | `tab return` 报 `tab ... is not borrowed` 或目标不存在 | `release_page()` 幂等返回 `returned=false`，不抛错；agent 停止并在新标签重来 |
| 借用期间用户接管（导航/输入） | 控制上下文失效 `control_context_invalid`，`effect_state=none` | 驱动自动 `cooperate sync` 后重试一次；仍失败则交还控制权 |
| 页面被整体替换 / 目标位移 | `target_moved`、`removed from its document` | 确认 `effect_state=none` 时按 `role+name` 语义重锚一次；否则要求重新观察 |

## 4. 配置

| 环境变量 | 作用 |
|---|---|
| `UUC_BSK_KEEP_SESSION` | `1`（默认）会话常驻、窗口复用；`0` 每次结束即关窗 |
| `UUC_BSK_WINDOW_MODE` | `borrow` / `own` / `auto`（默认 `auto`：有可借标签就借） |
| `UUC_BSK_BORROW_TIMEOUT` | 借用确认等待秒数（默认 60，同时决定客户端超时 = 该值 + 30） |
| `UUC_BSK_SCOPE` | 显式固定 caller scope；**默认不设**，避免把卡死会话的坏状态固化到固定名字上 |

驱动侧 API：`attach_page(url, tab_id=None, prefer_borrow=None)`、`release_page()`、`new_tab(url, background=False)`、`select_tab(id)`、`borrow(tab_id, confirm_timeout=...)`、`find_user_tabs(url_part=None)`、`list_tabs()`。

## 5. 遗留问题

1. **借用成功链路未实测**：需要用户在浏览器点一次"允许"；之后应验证 `return` 是否恢复到原窗口与原标签顺序。前置条件是**用户窗口里得有一个普通网页标签**（http/https/file），内部页不行。
2. **滞留标签无自动回收**：`scope=user` 的滞留标签不被 `tab close` 接受（非本人所有），只能由用户手动关闭或拖动。产品层可加"上一轮残留扫描"，提示用户处理。
3. **并发多 agent = 多窗口**：两个会话必然两个 Agent Window，除非改为串行共享单会话。
