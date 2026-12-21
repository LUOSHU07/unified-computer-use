# 动作 / 观察协议参考

本文件是 `SKILL.md` 的稳定细节，字段与语义以 `scripts/protocol.py` 为准。

## Action（动作）

JSON 字段：`type`（必填）、`target`、`value`、`artifact`、`meta`。

| type | target | value | 浏览器语义 | 桌面语义 |
|---|---|---|---|---|
| `navigate` | URL | — | 打开页面，返回标题 | 启动应用（target=exe 路径；`meta.class_name` 指定窗口类名；可选 `meta.args` 字符串列表、`meta.window_name` 精确窗口标题；进程复用/启动器转交需显式 `meta.allow_reuse=true`） |
| `click` | `@eN` / CSS / `role=…` | — | 点击元素 | 点击控件（InvokePattern，免鼠标） |
| `fill` | `@eN` / CSS | 文本 | 向元素输入 value | 向编辑区写入 value（`target` 忽略） |
| `read` | 可选 | — | 无 target 返回标题；有 target 读元素文本/输入值 | 读控件 ValuePattern 文本，非编辑控件回退到无障碍名称 |
| `press` | — | 组合键 | 键盘组合键 | 键盘组合键（预留，未实现） |
| `screenshot` | — | — | 截图到 `artifact` 路径 | （预留，未实现） |
| `snapshot` | — | — | 无障碍树快照（`aria_snapshot`），最多 40 个可动作角色；`@eN` 经 `get_by_ref` 惰性重解析，不持有 ElementHandle。返回 `meta.version`；`meta.cache=true` 时树未变只回 `meta.unchanged=true` 不重发整树 | 递归枚举最多 50 个支持类型的控件（深度≤15） |
| `observe` | — | — | 结构化优先观察：结构化足够返回 `kind=snapshot` + `@eN`；结构化不足（canvas 主导 / 无交互元素 / `meta.force_vision=true`）截图兜底返回 `kind=screenshot`，`meta.observation_source`/`decision_reason` 标注原因 | （预留，未实现） |
| `evaluate` | — | JS | 执行 JS 返回结果 | （预留，未实现） |
| `request_help` | — | 提示语 | 落盘请求并阻塞等待人工应答；`approve` 返回人工说明（kind=help），`deny` 抛 PermissionError | 同左 |
| `borrow_confirm` | 目标 | — | 借用标签页前阻塞确认门；`approve` 放行，`deny`/超时 fail-closed。运行时在 `attach_bsk_page` 借用前强制调用，未通过则降级自有窗口 | 借用窗口前确认门 |
| `cooperate` | — | 上下文 | 主动让出控制权给人工（等效 `ucu handoff --to human`），阻塞至人工 `handoff --to agent`，返回其 note（kind=cooperate） | 同左 |

人工协作两通道：

- **问答门**：`request_help`/`borrow_confirm` 写 `<workdir>/hre/req_<id>.json`，人工用 `ucu answer --id <id> --decision approve|deny [--text ...]` 应答。
- **控制权通道**：`ucu handoff --to human|agent` 随时接管/交还（状态存 `<workdir>/control.json`）；agent 的变更型动作（navigate/click/fill/press）在人工接管时自动阻塞，交还后失效旧快照，只读动作不受影响。

两者等待上限均 `meta.timeout`（秒，默认 300），超时/拒绝一律 fail-closed。

运行时强制拦截：`attach_bsk_page` 借用用户标签前必须先经 `borrow_confirm` 人工门（不依赖 agent 主动调用）；未经授权的已借用标签页上的任何 `meta.driver="bsk"` 动作都会被 `PermissionError` 拒绝。

### 路由（`meta.driver`）

- `meta.driver == "bsk"` → BrowserSkill 后端（驱动真实登录态浏览器，扩展 + `bsk` daemon）。
- `meta.driver == "desktop"` → 桌面驱动；其余（缺省）→ 内置 Playwright 浏览器驱动。
- `request_help` / `borrow_confirm` / `cooperate` 固定路由到人机层，与 `meta.driver` 无关。
- CLI 的 `--driver desktop` 等价于注入 `meta.driver="desktop"`。

### BrowserSkill 后端（`meta.driver="bsk"`）的错误语义

| 异常 | 触发 | 处置 |
|---|---|---|
| `BskStaleRefError` | `@eN` 在本标签页失效（导航/内容替换/人工操作） | 重新 `snapshot`，不要重放 |
| `BskBlockedError` | Intent WAL 存在未决副作用，该标签页被冻结 | 先核对页面真实状态，再 `recover(confirm=True)`；禁止重放 |
| `BskError` | 其他失败，带 `effect_state` | `none` 表示未发出输入，可重观察后再决策；`unknown` 必须核对 |

`navigate` 只接受 `http://` / `https://` / `file://`；其他 scheme 提前 `ValueError`，避免把 WAL 弄成 UNKNOWN 而冻结后续动作。
实测：bsk 后端（`meta.driver="bsk"`）额外拒绝 `file://`（报 `Navigating to local URL is blocked`），本地页面测试须走 `http://127.0.0.1:<port>` 服务（见 `benchmarks/bench_stress.py` 的 `serve()`）；Playwright 后端无此限制。
`recover(confirm=False)` 只报告未决项，不结案——UNKNOWN 意味着动作可能已经发生。

### `@eN` 定位（省 token 核心）

1. 先 `snapshot` 拿引用表：`[1] button 保存` 等，同时返回 `refs` 数组。
2. 后续动作用 `@e1` 定位，避免每次重传整棵树；浏览器保存快照时的 ElementHandle，桌面保存同一 UIAutomation 控件对象。
3. `target` 三种写法可用：`@eN` 引用 / `role=button name=保存` / 原生 CSS 选择器。
4. **引用只在当前快照的界面状态下有效**：浏览器导航后旧引用立即失效；DOM/桌面 UI 变化后也必须重新 snapshot。失效引用明确报错，不按序号猜测其他元素。

## Observation（观察）

JSON 字段：`kind`、`text`、`refs`、`artifact`、`meta`。

- `kind`：`snapshot` / `screenshot` / `text` / `help` / `cooperate` / `none`。
- `refs`：`[{"id":"@e1","kind":"button","name":"保存","extra":{...}}]`。
- `artifact`：截图/快照落盘的文件路径（省 token：大内容走文件，不内联）。

## CLI 响应约定

- 成功：`{"ok": true, "observation": {...}}`，exit 0。
- 失败：`{"ok": false, "error": "Type: message"}`，exit 1。

## 桌面测试文档隔离

为避免 Notepad 恢复用户已有会话，自检须先创建调用方自有的空白文件，再限定其精确窗口名；不能启动空白 Notepad 后盲写当前文档。例如（文件需先由调用方创建）：

```json
{"type":"navigate","target":"C:\\Windows\\System32\\notepad.exe","meta":{"driver":"desktop","class_name":"Notepad","allow_reuse":true,"args":["C:/work/ucu-owned-001.txt"],"window_name":"ucu-owned-001.txt - Notepad"}}
```

## daemon 线协议（`scripts/daemon.py`）

TCP 127.0.0.1，长度前缀 JSON：4 字节大端长度 + UTF-8 JSON 体。请求=动作 dict，响应=上面的 CLI 响应格式。
