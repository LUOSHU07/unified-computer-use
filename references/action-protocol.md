# 动作 / 观察协议参考

本文件是 `SKILL.md` 的稳定细节，字段与语义以 `scripts/protocol.py` 为准。

## Action（动作）

JSON 字段：`type`（必填）、`target`、`value`、`artifact`、`meta`。

| type | target | value | 浏览器语义 | 桌面语义 |
|---|---|---|---|---|
| `navigate` | URL | — | 打开页面，返回标题 | 启动应用（target=exe 路径；`meta.class_name` 指定窗口类名；可选 `meta.args` 字符串列表、`meta.window_name` 精确窗口标题；进程复用/启动器转交需显式 `meta.allow_reuse=true`） |
| `click` | `@eN` / CSS / `role=…` | — | 点击元素；目标名命中高风险词（清空/清库/删除/覆盖/提交/发送/支付…）时**运行时强制**先走 `request_help` 人工门，批准后才真正点击；返回 `meta.changed`；触发的浏览器下载自动落盘 `<workdir>/tmp/downloads/` 并在 `meta.downloads` 给出路径 | 点击控件（InvokePattern，免鼠标） |
| `fill` | `@eN` / CSS | 文本 | 向元素输入 value；返回 `meta.changed` | 向编辑区写入 value（`target` 忽略） |
| `read` | 可选 | — | 无 target 返回标题；有 target 读元素文本/输入值（`type=password` 只回 `••••••`，`meta.redacted=true`） | 读控件 ValuePattern 文本，非编辑控件回退到无障碍名称 |
| `press` | — | 组合键 | 键盘组合键；返回 `meta.changed` | 键盘组合键（预留，未实现） |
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

运行时强制拦截：`attach_bsk_page` 借用用户标签前必须先经 `borrow_confirm` 人工门（不依赖 agent 主动调用）；未经授权的已借用标签页上的任何 `meta.driver="bsk"` 动作都会被 `PermissionError` 拒绝。`--cdp` 连接外部浏览器前同样强制 `borrow_confirm`（target=`cdp:<url>`）。

### 运行时安全门（借鉴 Skydive 的交互语义）

- **动作-画面版本绑定**：`snapshot` 返回 `meta.version`（可动作树签名）。`click`/`fill`/`read`/`press` 带上 `meta.version` 时，驱动会校验它仍是最近一次快照且页面可动作树未变；过期或页面已变抛 `StaleSnapshotError`（`ValueError` 子类），必须重新 `snapshot` 复用新 `@eN`。不带 `meta.version` 时保持原行为。
- **高危动作门**：`click` 目标可读名称命中高风险词（中文：清空/清库/清盘/清除/删除/永久删除/移除/覆盖/重置/格式化/销毁/注销/停用/提交/发送/支付/付款/下单/结账/确认订单；英文：delete/remove/erase/wipe/purge/truncate/overwrite/reset/destroy/deactivate/submit/send/pay/purchase/checkout/place order）时，动作**不派发**，运行时自动发 `request_help`（target=按钮名），人工 `ucu answer --id <id> --decision approve` 后才真正点击；拒绝/超时抛 `PermissionError`。等待上限 `meta.confirm_timeout`（默认 300 秒；null/非数字回退默认）；宿主机设 `UUC_DANGER_GATE=0` 可关闭本门。目标若是 CSS 选择器，浏览器驱动会先读首元素的 aria-label/可见文本再判定（尽力而为，仍建议用 `@eN` 或 `role=… name=…`）。
- **执行回执**：`click`/`fill`/`press` 的观察带 `meta.changed`（动作前后 url/title/aria 全文指纹是否变化），`false` 表示已派发但未观察到界面变化，不要直接当作成功。
- **下载落盘**：`click` 触发的浏览器下载（`a[download]`、blob 导出等）自动保存到 `<workdir>/tmp/downloads/`，重名自动加 `-1`/`-2`，绝对路径回传在 `meta.downloads`；未触发下载时该字段不出现。需要交付到 `./output/` 时由 agent 复制过去即可。
- **人工停止**：`ucu stop` 写 `control.json` 的 `stop=true` 并接管控制权——未决的人工门等待（问答门/接管等待）立即以 `PermissionError` 结束，后续动作被拒；人工 `ucu handoff --to agent` 交还后恢复。
- **演练**：`ucu run --dry-run` 只解析/校验动作并回显 `{"dry_run":true,"action":{...}}`，不创建运行时、不派发。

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
- `ucu run --dry-run`：仅校验并回显动作，不派发。
- `ucu stop` / `ucu handoff --to agent`：人工立即停止 / 交还恢复。

## 桌面测试文档隔离

为避免 Notepad 恢复用户已有会话，自检须先创建调用方自有的空白文件，再限定其精确窗口名；不能启动空白 Notepad 后盲写当前文档。例如（文件需先由调用方创建）：

```json
{"type":"navigate","target":"C:\\Windows\\System32\\notepad.exe","meta":{"driver":"desktop","class_name":"Notepad","allow_reuse":true,"args":["C:/work/ucu-owned-001.txt"],"window_name":"ucu-owned-001.txt - Notepad"}}
```

## daemon 线协议（`scripts/daemon.py`）

TCP 127.0.0.1，长度前缀 JSON：4 字节大端长度 + UTF-8 JSON 体。请求=动作 dict，响应=上面的 CLI 响应格式。
