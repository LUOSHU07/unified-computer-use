---
name: unified-computer-use
description: >-
  统一界面自动化执行层：用同一套 JSON 动作/观察协议驱动本地浏览器
  （Edge/Chrome/Chromium，Playwright）与 Windows 桌面应用（UI Automation），
  带人工确认门。仅在任务要求操作真实 GUI 时使用：点击、填表、切换页签、截图、
  读屏，或经确认借用已登录窗口；不用于 HTTP API 调用、文件读写或离线代码生成。
  Unified GUI execution layer driving a local browser (Edge/Chrome/Chromium via
  Playwright) and Windows desktop apps (UI Automation) through one JSON
  Action/Observation protocol with human-in-the-loop gates. Use only for tasks
  that operate a real GUI (click, fill, switch tabs, screenshot, read on-screen
  control text, or confirmed borrow of a user's window); not for API/HTTP calls,
  file edits, or code generation without a GUI.
---

# 统一 Computer-Use 运行时

让 agent 通过一套 JSON 协议操作本地浏览器（Edge/Chrome）与 Windows 桌面应用，动作与观察跨域统一，并带人机协作门。

## 统一入口约定（本机多 agent 共用）

本机并存 `computer-use`、`desktop-app-control`、`browser-automation-cdp`、`playwright` 等实现。
**日常 GUI 操作统一走本 skill**；只有下列情况才换用别的实现：

- 需要 Playwright 原生 API 或写 UI 测试脚本 → `playwright`；
- 大批量采集并要求 CSV/JSON 落盘、登录态过期监控 → `browser-automation-cdp`；
- 需要 COM 精细控制 Office（Word/Excel/PPT）→ `desktop-app-control` 的 COM 路径。

把它们的更好做法并入本入口的做法、判定规则与护栏接入方式见 `references/unified-entry.md`。

## 硬性规则（从其他实现并入，全部 agent 共用）

1. **接口优先级**：COM / CLI / HTTP API > 浏览器 CDP（本 skill 的 bsk）> 桌面 UIA 点击 > 剪贴板与坐标点击。
   能用稳接口就不要模拟鼠标。
2. **一步一动、一步可改**：变更型动作逐个执行并逐个报告（`[步 k/n] 动作 → 结果 → 下一步`），
   不要一口气跑完再汇报；用户要能随时叫停。
3. **回退成本 ≤ 1 步**：改文件前先备份；改 GUI 前记下初始状态。
4. **不重放未确认的副作用**：`effect_state=unknown` 时只重新观察核对，绝不自动重试变更动作。
5. **后台优先**：优先 UIA/CDP 而非坐标点击，避免抢走用户的光标与焦点。
6. **导航前过护栏**：`scripts/drivers/guard.py` 的 `refusal_reason(url)`，命中即拒绝，不自行维护黑名单。

## 何时用

- 任务要求**真实操作 GUI**：点按钮、填表单、读页面/控件文本、截图。
- 需要**跨浏览器与桌面**的统一动作（如"网页读数据 → 记事本写入"）。
- 需要**人机协作**：借用现有窗口前确认、请求人工完成验证码/登录。

**不要用**（近邻非触发）：纯 API/HTTP 调用、文件读写、文本生成/代码编写等不涉及 GUI 的任务。

## 快速开始

入口是 `scripts/ucu.py`（CLI，JSON 进 / JSON 出，任何能跑 shell 的 agent 都能调）：

```bash
# 依赖自检
python scripts/ucu.py doctor

# 单次 in-process：stdout 输出 {"ok":true,"observation":{...}}
python scripts/ucu.py run --json '{"type":"navigate","target":"https://example.com"}'
echo '{"type":"snapshot"}' | python scripts/ucu.py run
# 桌面必须先绑定窗口；跨动作用下方 daemon 复用同一会话，不能在全新进程中直接 read。
```

动作字段与 `@eN` 定位规则见 `references/action-protocol.md`。

演练与人工停止：`ucu run --dry-run --json '…'` 只校验并回显动作、不派发；人工随时 `ucu stop --workdir <wd>` 立即终止当前人工门等待并拒绝后续动作，`ucu handoff --to agent` 交还后恢复。

桌面 UIA 在真实应用里反复失败的六类定位问题（同名控件、坐标落在视口外、滚轮滚动、键名、窗口定位、状态验证）见 `references/desktop-uia-pitfalls.md`。写桌面自动化前先读它，能省掉整轮无效点击。

## 两种运行模式

1. **in-process（默认）**：`ucu run`，每次拉起运行时、用完即关。无状态、无残留，但启动成本高（浏览器 ~1s、桌面应用 ~3s）。
2. **daemon 常驻（多动作/长任务推荐）**：
   ```bash
   # 复用优先：已有 daemon 直接复用，没有才 detach 启动并等预热完成。
   # 每个任务开头调一次，之后全程用 call——避免每次任务重启 daemon 都重连 CDP、再弹一次授权框。
   python scripts/ucu.py ensure-daemon
   # 其它进程发动作，浏览器/应用状态跨调用复用
   python scripts/ucu.py call --json '{"type":"navigate","target":"https://example.com"}'
   python scripts/ucu.py call --json '{"type":"snapshot"}'
   # 桌面须先绑定窗口，再在同一 daemon 会话读写；隔离示例见 action-protocol.md。
   # 测试不要直接启动空白 Notepad：它可能恢复用户已有文档。
   ```
   daemon 需在能 breakaway 的持久宿主里运行（受限沙箱只能 in-process）。`ensure-daemon` 返回
   `status=reused`（已复用）或 `status=started`（刚启动、预热已完成）；启动日志在默认
   workdir 的 `daemon.log`。

   **统一约定（复用生效的前提）**：所有 agent **省略 `--workdir` 与 `--port`**，用同一个默认值
   （workdir=`%LOCALAPPDATA%\ucu\work`，port=52810）。`ensure-daemon` 按「同 workdir + 同端口」
   判断是否复用；各自传不同 workdir 会各起一个 daemon、各连一次 CDP、各弹一次授权框。

## 接管已打开的浏览器（CDP）

用 `--cdp` 连接一个**已在运行**的浏览器（通过 DevTools Protocol），而不是新开一个进程，两种运行模式都支持：

```bash
# 先让目标浏览器开启远程调试（注意 Chrome/Edge 136+ 对默认 profile 的限制）
# 目标浏览器需以独立 user-data-dir 启动，或在 chrome://inspect 勾选 + 授权
python scripts/ucu.py run --cdp http://localhost:9222 --json '{"type":"navigate","target":"https://example.com"}'
python scripts/ucu.py serve --cdp http://localhost:9222 --port 52810   # daemon 常驻接管
```

- 连接模式下 `close()` 只断开连接，**不会关闭**用户自己的浏览器。
- 运行时强制门：`--cdp` 建立连接前，运行时自动发 `borrow_confirm`（目标 `cdp:<url>`）；人工 `ucu answer --decision approve` 之前不会连接，拒绝或超时一律 fail-closed 并抛 `PermissionError`。
- Chrome/Edge **136+** 忽略指向默认 profile 的 remote-debugging 开关；**144+** 连接时按 `chrome://inspect/#remote-debugging` 的提示授权。
- 用独立 `--user-data-dir` 隔离调试；需要登录时通过 `request_help` 让人工在独立 profile 中完成，不复制或绕过个人默认 profile 的保护。

## 有头交互式会话（人工协作）

`ucu session` 打开**可见浏览器**常驻，逐行 JSON 动作 → 观察。人工有两种协作方式：

```bash
python scripts/ucu.py session --workdir .\ucu-session   # 默认有头；--headless 关掉
# 就绪后 stdout 输出 {"event":"ready","headed":true,"workdir":...,"hre":...}
{"type":"navigate","target":"https://example.com"}
{"type":"snapshot"}
```

1. **随时接管 / 交还（控制权通道）**：人工在**任意时刻**、无需 agent 询问即可抢过控制：
   ```bash
   python scripts/control_panel.py --workdir <同一目录> --ontop   # 图形化：窗口点一下切换（推荐）
   # 或命令行兜底（同一通道，写同一 control.json）：
   python scripts/ucu.py handoff --workdir <同一目录> --to human        # 接管
   # ... 人工直接在可见浏览器里点击/输入 ...
   python scripts/ucu.py handoff --workdir <同一目录> --to agent --note "已登录完成"   # 交还
   ```
   控制面板（`scripts/control_panel.py` / 双击 `scripts/control_panel.bat`）显示「谁在控制」并提供「我来接管 / 交还 Agent」按钮，点一下即写 `control.json`，无需输命令。agent 的变更型动作（navigate/click/fill/press）在人工接管期间**自动阻塞**，交还后恢复并失效旧快照（迫使重新 snapshot）；只读动作（snapshot/read/screenshot/evaluate）不受影响。控制权存 `<workdir>/control.json`。

2. **问答式人工门（文件通道）**：agent 发 `borrow_confirm` / `request_help` 时阻塞，stderr 打印 `人工裁决待处理` 与请求 id，人工在另一终端应答：
   ```bash
   python scripts/ucu.py answer --workdir <同一目录> --id <id> --decision approve|deny [--text ...]
   ```
   超时（`meta.timeout` 秒，默认 300）或拒绝一律 fail-closed。

`cooperate` 动作 = agent 主动让出控制权（等效 `handoff --to human`）并阻塞，人工交还后带回其 note。

## 安全规则（必须遵守）

- **借用确认强制门**：bsk 后端借用用户标签时，运行时**强制**先走 `borrow_confirm` 文件门（`ucu answer ... --decision approve`），未通过、被拒绝或超时一律 fail-closed 并降级自有 Agent Window；通过后 `tab borrow` 仍会弹出浏览器确认框，用户点「允许」才完成借用。未经确认，运行时拒绝任何在已借用标签页上的动作。
- **CDP 接管强制门**：`--cdp` 连接前运行时同样先发 `borrow_confirm`（目标 `cdp:<url>`），未获批准不建立连接；调试授权框与快通道（须显式 `UUC_FAST_SHOT=1`）的「允许远程调试」框一律由人工点击，程序不自动点。
- **不请求放开沙箱全盘权限**：浏览器或依赖启动失败时按 `ucu doctor` 的报错修复（`UUC_BROWSER_PATH`、`python -m playwright install chromium`），临时目录（`TMP`/`TEMP`/`TMPDIR`/`MAC_CHROMIUM_TMPDIR`）已由驱动自动指向 `workdir/tmp`；不得请求放开沙箱全部权限或关闭沙箱。
- **不碰真实默认 profile**：浏览器驱动用 Playwright 独立实例，不注入用户的日常登录态。
- **高危动作强制门**：`click` 的目标名命中高风险词（清空/清库/删除/覆盖/重置/提交/发送/支付/下单…）时，运行时不会直接点击，而是自动发 `request_help` 等人工 `ucu answer --id <id> --decision approve`；拒绝或超时（默认 300 秒，`meta.confirm_timeout` 可调）一律不点击。宿主机可用 `UUC_DANGER_GATE=0` 关闭。
- **动作绑定画面版本**：把 `snapshot` 返回的 `meta.version` 放进 `click`/`fill`/`read`/`press` 的 `meta.version`，页面一变或版本过期即抛 `StaleSnapshotError`，必须重新 `snapshot`；`click`/`fill`/`press` 的观察带 `meta.changed`，`false` 表示已派发但未观察到界面变化。`click` 触发的浏览器下载自动存到 `<workdir>/tmp/downloads/`，路径见 `meta.downloads`。
- **request_help**：验证码/登录/需要人工判断的步骤，发 `request_help` 交回人工，不硬闯。
- **错误统一返回**：所有异常转为 `{"ok":false,"error":"..."}`（exit 1），agent 据此判读，不要靠猜。

## 局限（已知）

- 桌面驱动仅支持 Windows UIA，且 `uiautomation` 在 Windows 动作调用时才延迟导入：macOS/Linux 上导入 runtime / 运行 `ucu doctor` 不会报错，执行桌面动作会明确报「仅支持 Windows」。不保证适配自绘界面、远程图像、Citrix 等场景。浏览器驱动在 Windows/macOS/Linux 均自动探测系统 Edge/Chrome/Chromium（macOS 查 `/Applications`，Linux 查 PATH，可用 `UUC_BROWSER_PATH` 覆盖）；系统没有浏览器时回退 Playwright 自带 Chromium（`python -m playwright install chromium` 安装），`ucu doctor` 对两者都认。启动前驱动把 `TMP`/`TEMP`/`TMPDIR`/`MAC_CHROMIUM_TMPDIR` 指向 `workdir/tmp`，受限沙箱无需系统临时目录写权限。
- 浏览器 `observe` 已实现为**结构化优先 + 视觉兜底**：结构化足够返回 `@eN` 引用，结构化不足（canvas 主导、无交互元素、或 `meta.force_vision=true`）才截图，由调用方做视觉分析。桌面 `press/screenshot/evaluate/observe` 尚未实现，预留动作会明确报错。
- 人工协作分两通道：**问答门**（`borrow_confirm`/`request_help` 落盘 `<workdir>/hre/req_<id>.json`、`ucu answer` 应答）与**控制权通道**（`ucu handoff --to human|agent` 或控制面板点一下随时接管/交还，`cooperate` 让出并等交还；`ucu stop` 立即打断等待并拒绝后续动作）。两者均默认 fail-closed，`meta.timeout`（秒，默认 300）控制等待上限。控制权通道已有图形化（`control_panel.py`）；问答门仍走 CLI/文件应答。
- **bsk 窗口复用**：`UUC_BSK_KEEP_SESSION=1`（默认）下，一个 scope 的 Agent Window **只建一次、跨调用复用**，不会每次操作都新开窗口。想每次独立窗口设 `=0`。借用是「移入式」——`tab borrow` 把用户标签移入 Agent Window、`tab return` 归还；**原地借用（不新建窗口、在用户窗口直接操作）bsk 0.6.0 尚不支持**（动作命令报 `permission_denied: Actions require an owned task tab`），需求见 `references/in-place-borrow-request.md`。
- daemon 需在**能 breakaway 的持久宿主**里运行；受限沙箱只能 in-process。daemon 绑定 127.0.0.1 但无认证，只在可信本机启动。
- 浏览器快照基于无障碍树（`aria_snapshot(mode='ai')`），最多 40 个可动作角色，`@eN` 经 `get_by_ref` 惰性重解析、不持有 ElementHandle；每次返回 `meta.version`（可动作树签名），`meta.cache=true` 时若树未变只回 `meta.unchanged=true` 版本标记、不重发整树（省 token），调用方复用上次 `@eN`。桌面递归快照最多 50 个、深度≤15。无标签控件 / canvas 等树为空处需 `observe` 视觉兜底。
- 桌面窗口绑定以新启动进程 PID 为最高优先级；应用复用旧进程或由启动器转交新进程时，必须显式传 `meta.allow_reuse=true`，候选新窗口须匹配已有实例 PID 或目标 exe 名称，否则安全失败。可用 `meta.args` 和精确 `meta.window_name` 指定任务自有文件，测试禁止启动空白 Notepad 操作其恢复会话。

### 依赖版本下限

`playwright>=1.65`。`@eN` 引用依赖 `Page.get_by_ref`，实测 **1.62.0 没有、1.65.1 有**；低于下限时所有 `@eN` 动作不可用。`ucu doctor` 会做**能力检测**而非只查能否 import，缺该 API 时报 `MISSING get_by_ref` 并给出升级命令，返回码 1。

### bsk 后端的 screenshot 耗时

当前实测 **273 ms**（example.com，n=8，范围 223–325 ms）。改用常驻 CDP 快通道后为 **110–154 ms**，见下一节。

早期曾记录「约 2000 ms 固定开销」（空白页 1990 ms、正常页 2001 ms、GitHub 首页 2015 ms 几乎相同），据此推断成本在扩展侧捕获链路（捕获前经 `Af` 做 overlay begin/end，并经 `Nf` 以 `{format:'png', maxWidth:32, maxHeight:32}` 先占用一次预览）。**该结论在禁用 AdGuard 扩展后不再复现**，2 秒这一数量级应视为当时环境的产物，不要据此做预算或选型。

排查提示：测 `--full-page` 这类参数组合时必须检查返回码，否则「36 ms 就返回」其实是参数校验失败，会被误读成性能提升。

#### 加速路径：常驻 CDP 快通道（推荐）

同一标签页实测（example.com，n=8）：bsk `screenshot` **273 ms**，CDP **110–154 ms**。
走常驻 daemon 时截图复用同一条 Playwright 连接：

```bash
# 复用优先：已有 daemon 直接复用；没有才 detach 启动，启动时连接一次（弹一次授权框，需人工点「允许」）
python scripts/ucu.py ensure-daemon
```

启动日志出现 `[ucu] CDP 快通道已就绪，截图复用此连接` 即生效，之后所有
`{"type":"screenshot","meta":{"driver":"bsk"}}` 请求都走 CDP，返回 `meta.backend="cdp"`。

端点来自浏览器的 `DevToolsActivePort`（第一行端口，第二行 `/devtools/browser/<uuid>`），
每次连接前重读——UUID 随浏览器重启变化。该服务器的 `/json/version` 返回 **404**，
必须用文件里的 `ws://` 端点直连；也不要加 `--remote-debugging-port`，实测它会压制
`edge://inspect` 开关提供的服务器。

每次新建 CDP 连接，Edge 都弹「是否允许远程调试?」确认框，且它出现在浏览器所在显示器
（多屏时可能是副屏）。该确认必须由人工亲自点「允许」，程序不会自动点击；
快通道默认关闭，只有显式设置 `UUC_FAST_SHOT=1` 时才预热（且要求控制权在 agent 一侧）。

**弹框没有「永久关闭」开关**（Chrome/Edge 136+ 的安全设计，拦的就是「外部进程接入默认
profile 的已运行浏览器」）。唯一能根除的是改用独立 `--user-data-dir` + `--remote-debugging-port`
启动（但 bsk 扩展在默认 profile，登录态不在独立目录）。保留登录态时，把弹框降到最低的关键是
**复用同一 daemon 进程**：连接只在其首次启动时建一次，之后断连/浏览器重启才重连一次。

实现要点（改动前必读）：

- Playwright sync API **每个线程只允许一个实例**。daemon 里 `BrowserDriver` 已占用主线程，
  `FastShot` 必须在自己的线程池里执行，否则报 `using Playwright Sync API inside the asyncio loop`。
- 临时目录要指向确定可写的位置（默认 `./.ucu-tmp`）。Playwright 的 Node 子进程在受限环境下
  往 C: 用户目录建临时目录会被拒，症状是 connect 卡在 `<ws connecting>` 直到超时，
  错误信息只显示 Timeout。
- 停在 `ntp.msn.cn` 这类带动画背景的页面上，`Page.screenshot` 会挂到超时；这是页面问题，
  不是通道问题。

#### 已验证不可行的路径（勿重复投入）

| 方案 | 做法 | 结果 |
|---|---|---|
| Windows 截窗 | `PrintWindow(hwnd, PW_RENDERFULLCONTENT)` | 53.7 ms，但**页面区域全白**；Chromium 的 GPU 合成内容抓不到，只有浏览器栏有像素 |
| 标准 CDP 发现 | 探测 `127.0.0.1:<port>/json/version` | 全 404；显式 `--remote-debugging-port` 在 Edge 136+ 默认 profile 上被忽略，且会压制 inspect 服务器 |

单次进程（非 daemon）不要启用快通道：每个进程都要重新连接并等一次授权，得不偿失。

## 验证

```bash
python scripts/verify.py               # 协议往返 + 浏览器→记事本 e2e + CLI 冒烟
python scripts/test_actions.py         # 动作覆盖 + 引用失效 + 桌面窗口隔离
python scripts/test_snapshot_cache.py  # 快照缓存（meta.cache 省 token）
python scripts/test_vision_fallback.py # observe 结构化优先 + 视觉兜底
python scripts/test_human_gate.py      # 人工裁决门 approve/deny/done/超时
python scripts/test_handoff.py         # 控制权通道：随时接管/交还、变更动作阻塞、旧快照失效
python scripts/test_session.py         # 有头会话端到端 + 人工门应答
```

全部以 exit 0 为通过。市场调研与本项目的实际边界见 `references/market-comparison.md`。
