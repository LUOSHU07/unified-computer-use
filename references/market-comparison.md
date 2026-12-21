# 市面方案客观对照与本项目边界

> 资料核对日期：2026-11-25。外部能力仅按官方文档/仓库归纳，未把宣传语当成同机实测；本项目性能只引用本仓库既有实测记录，未做跨产品同场性能测试，因此不写“比某产品快 N 倍”。

## 1. 竞品不是同一层，不能做简单总排名

- **结构化执行工具**：Playwright CLI/MCP、agent-browser、Chrome DevTools MCP——给编码 agent 提供浏览器驱动。
- **完整浏览器智能体**：browser-use——模型规划任务、写代码、操作浏览器并返回结果。
- **通用视觉 Computer Use**：Claude/OpenAI Computer Use、UI-TARS——用截图与鼠标键盘跨浏览器和桌面。
- **Windows 智能体**：Microsoft UFO²/UFO³——深度 Windows 控件、GUI＋API、多智能体编排。
- **企业 RPA**：UiPath、Power Automate Desktop——稳定选择器、长期流程、遗留系统和治理能力。

本项目属于**轻量本地执行层＋统一协议原型**，不是其中任意一类的完整替代品。

## 2. 代表性能力对照

| 代表 | 官方资料已明确的能力 | 对本项目的实际启示 |
|---|---|---|
| [Playwright CLI](https://github.com/microsoft/playwright-cli) / [MCP](https://github.com/microsoft/playwright-mcp) | 无障碍快照、引用定位、CLI 会话、CDP/扩展接管、持久 profile、录制、网络与会话仪表盘等 | `@eN + CLI + CDP` 不是差异化独有项；浏览器底层无需重复造完整工具链。 |
| [agent-browser](https://github.com/vercel-labs/agent-browser) | Rust CLI、`@eN`、daemon、CDP、MCP、session/profile、auth、云 provider、debug 命令 | 是浏览器侧最直接对照；其浏览器覆盖明显更完整，本项目应突出跨桌面统一协议而非浏览器功能数量。 |
| [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) | CLI＋MCP＋skills，网络、console、performance trace、LCP/内存调试，支持接管 Chrome；官方只保证 Chrome/Chrome for Testing | 本项目不应宣称替代网络/性能调试；这类需求应直接复用 DevTools。 |
| [browser-use](https://github.com/browser-use/browser-use) | 模型在持续 Python REPL 中编写代码并经 raw CDP 操作浏览器，支持本地/云浏览器、结构化结果、云端登录 profile | 它解决“从需求到结果的智能体闭环”；本项目只解决“结构化动作的本地执行”，没有内置任务规划与结果判断。 |
| [Claude Computer Use](https://docs.anthropic.com/en/docs/agents-and-tools/tool-use/computer-use-tool) / [OpenAI Computer Use](https://platform.openai.com/docs/guides/tools-computer-use) | 截图＋鼠标键盘跨浏览器/桌面，执行环境由调用方实现，要求隔离与人工确认 | 视觉路径覆盖更广，但有模型/token/坐标不确定性；本项目在 UIA/标准 DOM 可访问元素上更确定，缺失视觉兜底。 |
| [UI-TARS Desktop](https://github.com/bytedance/UI-TARS-desktop) | 本地/远程 computer 与 browser operator，Windows/macOS/Browser，视觉模型与本地方案 | 自绘界面和无 UIA 控件时需要这类视觉方案，本项目不能凭 UIA 宣称“任意软件”。 |
| [Microsoft UFO](https://github.com/microsoft/UFO) | Windows UIA、Win32、WinCOM、视觉＋UIA 混合检测、GUI＋API、多设备编排 | 当前 DesktopDriver 是轻量子集，桌面成熟度远低于 UFO；应做真实应用矩阵，不与其争“AgentOS”。 |
| [UiPath](https://www.uipath.com/platform/agentic-automation/rpa/ui-automation) / [Power Automate Desktop](https://learn.microsoft.com/en-us/power-automate/desktop-flows/ui-elements) | 稳定选择器、计算机视觉、遗留系统/Citrix、Windows/macOS（UiPath）、桌面与网页流程 | 本项目适合 agent 临时、小范围任务，不具备企业 RPA 的高吞吐与治理证据。 |

## 3. 当前代码的真实范围

| 域 | 已实测支持 | 明确不支持/未验证 |
|---|---|---|
| 浏览器 | `navigate/click/fill/read/press/snapshot/observe/evaluate/screenshot` | 快照基于无障碍树 `aria_snapshot`，最多 40 个可动作角色；canvas/无标签控件靠 `observe` 视觉兜底；Shadow DOM/跨域 iframe 未验证 |
| Windows 桌面 | `navigate(启动并绑定新窗口)/click/fill/read/snapshot` | `press/screenshot/evaluate/observe` 未实现；仅 UIA 可用控件，未完成通用应用适配矩阵 |
| 人机协作 | 三种协议原语；**问答门**（`request_help`/`borrow_confirm` 文件 req/res + `ucu answer`）与**控制权通道**（`ucu handoff --to human|agent` 随时接管/交还、`cooperate` 让出）；agent 变更动作接管期间自动阻塞；bsk 借用由运行时强制 `borrow_confirm` | 没有图形化授权 UI；`--cdp` 接管路径不走 `borrow_confirm` |
| 接入方式 | 单次 `run`、常驻 `serve/call`、CDP 接管、JSON stdout | daemon 无认证；不可在不受信本机暴露；暂无原生 MCP 适配 |

## 4. 可保留的差异与继续投入方向

1. **统一协议仍然有意义**：浏览器与两类 Windows UIA 操作共享 Action/Observation，任意能运行 shell 的 agent 都可调用，无特定模型绑定。
2. **结构化与视觉可互补**：优先复用 DOM/UIA 的确定性；无控件覆盖时再考虑截图/视觉，不必用视觉替代所有操作。
3. **浏览器不再比谁功能多**：应借鉴 Playwright/agent-browser 的会话、诊断与 ref 失效纪律，必要时把底层委托给成熟驱动。
4. **桌面优化应以真实应用矩阵验收**：Notepad 只能证明一条可行路径，不能推出 Office、专业科研软件、终端、自绘界面均已适配。
5. **安全能力须可执行而非只写规则**：bsk 借用已由运行时强制 `borrow_confirm` 拦截；CDP 接管与敏感动作的显式授权仍待接入运行时，并应增加调用方隔离和审计。

## 5. 性能证据的正确用法

本仓库既有本机测试显示了当前实现的操作延迟；它只是特定环境中的 A 级实测，不是跨工具比较。详细条件见原 PoC 的 `BENCH.md`。Chrome 136 默认 profile 限制与 Chrome 144 授权交互应分别按[官方安全公告](https://developer.chrome.com/blog/remote-debugging-port)和[官方配置指南](https://developer.chrome.com/docs/devtools/agents/get-started/configuration)处理，不用复制个人 profile 作为规避方案。
