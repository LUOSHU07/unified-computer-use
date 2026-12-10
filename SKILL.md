---
name: unified-computer-use
description: >-
  Drive a local browser (Edge/Chrome via Playwright) and Windows desktop apps
  (via UI Automation) through one unified JSON Action/Observation protocol with
  human-in-the-loop gates. Use when the task requires operating a real GUI —
  clicking, filling, navigating, snapshotting elements, reading screen text, or
  borrowing a human's window — instead of an API, file edit, or pure text output.
  Not for API/HTTP requests, file operations, or code generation without a GUI.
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

桌面 UIA 在真实应用里反复失败的六类定位问题（同名控件、坐标落在视口外、滚轮滚动、键名、窗口定位、状态验证）见 `references/desktop-uia-pitfalls.md`。写桌面自动化前先读它，能省掉整轮无效点击。

## 两种运行模式

1. **in-process（默认）**：`ucu run`，每次拉起运行时、用完即关。无状态、无残留，但启动成本高（浏览器 ~1s、桌面应用 ~3s）。
2. **daemon 常驻（多动作/长任务推荐）**：
   ```bash
   # 在独立持久终端里启动（不能在受限沙箱的 Job Object 里跑，它不允许 breakaway）
   python scripts/ucu.py serve --port 52810
   # 其它进程发动作，浏览器/应用状态跨调用复用
   python scripts/ucu.py call --json '{"type":"navigate","target":"https://example.com"}'
   python scripts/ucu.py call --json '{"type":"snapshot"}'
   # 桌面须先绑定窗口，再在同一 daemon 会话读写；隔离示例见 action-protocol.md。
   # 测试不要直接启动空白 Notepad：它可能恢复用户已有文档。
   ```

## 接管已打开的浏览器（CDP）

用 `--cdp` 连接一个**已在运行**的浏览器（通过 DevTools Protocol），而不是新开一个进程，两种运行模式都支持：

```bash
# 先让目标浏览器开启远程调试（注意 Chrome/Edge 136+ 对默认 profile 的限制）
# 目标浏览器需以独立 user-data-dir 启动，或在 chrome://inspect 勾选 + 授权
python scripts/ucu.py run --cdp http://localhost:9222 --json '{"type":"navigate","target":"https://example.com"}'
python scripts/ucu.py serve --cdp http://localhost:9222 --port 52810   # daemon 常驻接管
```

- 连接模式下 `close()` 只断开连接，**不会关闭**用户自己的浏览器。
- Chrome/Edge **136+** 忽略指向默认 profile 的 remote-debugging 开关；**144+** 连接时按 `chrome://inspect/#remote-debugging` 的提示授权。
- 用独立 `--user-data-dir` 隔离调试；需要登录时通过 `request_help` 让人工在独立 profile 中完成，不复制或绕过个人默认 profile 的保护。

## 有头交互式会话（人工协作）

`ucu session` 打开**可见浏览器**常驻，逐行 JSON 动作 → 观察。人工有两种协作方式：

```bash
python scripts/ucu.py session --workdir <workdir>\ucu-session   # 默认有头；--headless 关掉
# 就绪后 stdout 输出 {"event":"ready","headed":true,"workdir":...,"hre":...}
{"type":"navigate","target":"https://example.com"}
{"type":"snapshot"}
```

1. **随时接管 / 交还（控制权通道）**：人工在**任意时刻**、无需 agent 询问即可抢过控制：
   ```bash
   python scripts/ucu.py handoff --workdir <同一目录> --to human        # 接管
   # ... 人工直接在可见浏览器里点击/输入 ...
   python scripts/ucu.py handoff --workdir <同一目录> --to agent --note "已登录完成"   # 交还
   ```
   agent 的变更型动作（navigate/click/fill/press）在人工接管期间**自动阻塞**，交还后恢复并失效旧快照（迫使重新 snapshot）；只读动作（snapshot/read/screenshot/evaluate）不受影响。控制权存 `<workdir>/control.json`。

2. **问答式人工门（文件通道）**：agent 发 `borrow_confirm` / `request_help` 时阻塞，stderr 打印 `人工裁决待处理` 与请求 id，人工在另一终端应答：
   ```bash
   python scripts/ucu.py answer --workdir <同一目录> --id <id> --decision approve|deny [--text ...]
   ```
   超时（`meta.timeout` 秒，默认 300）或拒绝一律 fail-closed。

`cooperate` 动作 = agent 主动让出控制权（等效 `handoff --to human`）并阻塞，人工交还后带回其 note。

## 安全规则（必须遵守）

- **borrow_confirm 默认 fail-closed**：操作真实窗口/标签页前，调用方须显式执行 `borrow_confirm` 并等人工 approve；超时/拒绝即 `PermissionError`。它**不是自动拦截器**，不会强制阻止 `--cdp`。
- **不碰真实默认 profile**：浏览器驱动用 Playwright 独立实例，不注入用户的日常登录态。
- **request_help**：验证码/登录/需要人工判断的步骤，发 `request_help` 交回人工，不硬闯。
- **错误统一返回**：所有异常转为 `{"ok":false,"error":"..."}`（exit 1），agent 据此判读，不要靠猜。

## 局限（已知）

- 桌面驱动只支持 Windows UIA 暴露的控件与 Control Pattern；不保证适配自绘界面、远程图像、Citrix 等场景，macOS/Linux 需另接后端。
- 浏览器 `observe` 已实现为**结构化优先 + 视觉兜底**：结构化足够返回 `@eN` 引用，结构化不足（canvas 主导、无交互元素、或 `meta.force_vision=true`）才截图，由调用方做视觉分析。桌面 `press/screenshot/evaluate/observe` 尚未实现，预留动作会明确报错。
- 人工协作分两通道：**问答门**（`borrow_confirm`/`request_help` 落盘 `<workdir>/hre/req_<id>.json`、`ucu answer` 应答）与**控制权通道**（`ucu handoff --to human|agent` 随时接管/交还，`cooperate` 让出并等交还）。两者均默认 fail-closed，`meta.timeout`（秒，默认 300）控制等待上限。尚无图形化授权 UI，人工通过 CLI/文件应答。
- daemon 需在**能 breakaway 的持久宿主**里运行；受限沙箱只能 in-process。daemon 绑定 127.0.0.1 但无认证，只在可信本机启动。
- 浏览器快照基于无障碍树（`aria_snapshot(mode='ai')`），最多 40 个可动作角色，`@eN` 经 `get_by_ref` 惰性重解析、不持有 ElementHandle；每次返回 `meta.version`（可动作树签名），`meta.cache=true` 时若树未变只回 `meta.unchanged=true` 版本标记、不重发整树（省 token），调用方复用上次 `@eN`。桌面递归快照最多 50 个、深度≤15。无标签控件 / canvas 等树为空处需 `observe` 视觉兜底。
- 桌面窗口绑定以新启动进程 PID 为最高优先级；应用复用旧进程或由启动器转交新进程时，必须显式传 `meta.allow_reuse=true`，候选新窗口须匹配已有实例 PID 或目标 exe 名称，否则安全失败。可用 `meta.args` 和精确 `meta.window_name` 指定任务自有文件，测试禁止启动空白 Notepad 操作其恢复会话。

### 依赖版本下限

`playwright>=1.65`。`@eN` 引用依赖 `Page.get_by_ref`，实测 **1.62.0 没有、1.65.1 有**；低于下限时所有 `@eN` 动作不可用。`ucu doctor` 会做**能力检测**而非只查能否 import，缺该 API 时报 `MISSING get_by_ref` 并给出升级命令，返回码 1。

### bsk 后端的 screenshot 有约 2 秒固定开销

bsk 的 `screenshot` 实测 **约 2000 ms**，且与页面内容无关：空白页 1990 ms、正常页面 2001 ms、GitHub 首页 2015 ms，三者几乎相同。同一页面用 Playwright 后端只要 **174 ms**。

已排除的原因：CLI/daemon 通路（`status` 39 ms、`evaluate` 97 ms 均正常）、窗口是否在前台（差异 7.7 ms）、数据量（空白页同样 2 秒）、PNG 编码（产物仅 155–182 KB）。成本在扩展侧截图链路：捕获前经 `Af` 做 overlay begin/end，并经 `Nf` 以 `{format:'png', maxWidth:32, maxHeight:32}` 先占用一次预览。

没有 CLI 参数能绕过：`--timeout` 是 `--full-page` 的必选依赖，`--full-page` 又要求显式 `--observation`，单独使用都会立即报参数错误退出。**排查提示**：测这类参数组合时必须检查返回码，否则「36 ms 就返回」其实是快速失败，会被误读成性能提升。

需要频繁截图时走 `--driver browser`（Playwright）或在 `--cdp` 下直接调 CDP；用 bsk 时按约 2 秒/张预算时间。

#### 尝试过但不可行的加速路径（本机实测，勿重复投入）

为了让「bsk 操作 + 快速截图」在同一实例上共存，试了三条路，均失败：

| 方案 | 做法 | 结果 |
|---|---|---|
| Windows 截窗 | `PrintWindow(hwnd, PW_RENDERFULLCONTENT)` | 53.7 ms，**页面区域全白**；Chromium 的 GPU 合成内容抓不到，只有工具栏有像素 |
| 标准 CDP 发现 | 探测 `127.0.0.1:<port>/json/version` | 全 404；显式 `--remote-debugging-port` 在 Edge 136+ 的默认 profile 上被忽略 |
| 直连 inspect 端点 | 读 `DevToolsActivePort`（端口 + `/devtools/browser/<uuid>`）后 `connect_over_cdp(ws://...)` | WebSocket 握手超时 30 s；其它路径返回 403。该端点是 Edge 的 MCP 专用协议，不是标准 CDP |

根因是平台限制：**bsk 扩展只装在默认 profile，而标准 CDP 端口在默认 profile 上被 Edge 关闭**。同一个实例里二者无法同时具备。

`drivers/fast_shot.py` 保留为可选通道：它接受任意标准 CDP 端点（`UUC_CDP_URL`），失败会自动回退到 bsk 路径且在本会话内停用，不影响正确性。若将来在独立 profile 或允许调试端口的浏览器上使用，可直接生效；Playwright 独立实例实测截图 **173.8 ms**（同页面 bsk 2020 ms，差 11.6 倍）。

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
