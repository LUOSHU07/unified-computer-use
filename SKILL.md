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

## 安全规则（必须遵守）

- **borrow_confirm 默认拒绝**：操作真实窗口/标签页前，调用方须显式执行 `borrow_confirm` 并传入人工裁决；未显式 allow 即 `PermissionError`。当前它**不是自动拦截器**，不会强制阻止 `--cdp`。
- **不碰真实默认 profile**：浏览器驱动用 Playwright 独立实例，不注入用户的日常登录态。
- **request_help**：验证码/登录/需要人工判断的步骤，发 `request_help` 交回人工，不硬闯。
- **错误统一返回**：所有异常转为 `{"ok":false,"error":"..."}`（exit 1），agent 据此判读，不要靠猜。

## 局限（已知）

- 桌面驱动只支持 Windows UIA 暴露的控件与 Control Pattern；不保证适配自绘界面、远程图像、Citrix 等场景，macOS/Linux 需另接后端。
- `observe` 为协议预留，尚未实现；桌面 `press/screenshot/evaluate` 同样未实现。预留动作会明确报错。
- 阻塞式人工确认（borrow 的实时"等待人点同意"）未实现，当前用 `meta.allow` 模拟裁决。
- daemon 需在**能 breakaway 的持久宿主**里运行；受限沙箱只能 in-process。daemon 绑定 127.0.0.1 但无认证，只在可信本机启动。
- 浏览器快照最多 40 个可见交互元素；桌面递归快照最多 50 个、深度≤15。都不等同于完整无障碍树，复杂页面/应用需自行评估。
- 桌面窗口绑定以新启动进程 PID 为最高优先级；应用复用旧进程或由启动器转交新进程时，必须显式传 `meta.allow_reuse=true`，候选新窗口须匹配已有实例 PID 或目标 exe 名称，否则安全失败。可用 `meta.args` 和精确 `meta.window_name` 指定任务自有文件，测试禁止启动空白 Notepad 操作其恢复会话。

## 验证

```bash
python scripts/verify.py        # 协议往返 + 浏览器→记事本 e2e + CLI 冒烟
python scripts/test_actions.py  # 动作覆盖 + 引用失效 + 桌面窗口隔离
```

两者均以 exit 0 为通过。市场调研与本项目的实际边界见 `references/market-comparison.md`。
