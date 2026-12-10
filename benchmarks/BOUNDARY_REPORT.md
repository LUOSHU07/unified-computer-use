# bsk 后端边界测试报告

日期：2026-12-10　|　验证等级：A（实际运行）＋B（bsk CLI 帮助与官方文档静态复核）

对象：`scripts/drivers/bsk.py`（`meta.driver="bsk"`，把统一协议委托给 BrowserSkill `bsk` CLI）
环境：`bsk 0.6.0`、protocol 2.0、daemon `ws://127.0.0.1:52800`、Windows 11 10.0.26300、Edge + BrowserSkill 扩展。

## 一、结果

| 套件 | 内容 | 结果 |
|---|---|---|
| `scripts/test_bsk.py` | 纯逻辑：VOM 解析、ref 映射、错误分类 | **10/10** |
| `scripts/test_bsk_boundary.py` | 真实链路：31 项边界 | **31/31**，exit 0（浏览器连接时复跑确认） |

复跑说明：浏览器关闭后（`browsers connected 0`），边界套件以 **exit 2** 报“前置条件未满足”，不再抛 traceback。

## 二、发现并修复

### 1. Intent WAL 冻结会封锁该标签页的全部变更型动作

`bsk` 为每个动作写 Intent WAL。**新标签页首次导航失败**时（如 `foo://bar`、不安全端口），动作落 `UNKNOWN`，daemon 返回 `frozen: true`；此后该标签页的 `navigate/click/fill/press` 一律被拒：

```
mutating action blocked: prior tool.navigate on navigate:foo: (op-…) ended with an
uncertain side effect … Do not blindly replay the prior action.
```

实测恢复路径：

- `cooperate sync` **不能**自动调和（页面未加载时直接报 `the main page failed to load`），WAL 仍 `frozen: true`；
- `bsk ledger resolve --session <sid> --operation-id <op>` 成功结案，`frozen: false, pending_unknown: []`。

驱动处置：新增 `BskBlockedError`；`recover(confirm=False)` 只报告未决项并给出核对要求，`recover(confirm=True)` 才逐条 `ledger resolve`，结案后清空 context/observation 迫使重新观察。**不自动重放**。

### 2. 非法 URL 会污染 WAL，改为提前拒绝

`foo://bar`、`not a url`、`data:…`、`javascript:…` 在 `bsk` 侧都会先落 UNKNOWN 再失败。驱动现于 `navigate` 前校验 scheme（仅 `http/https/file`），四项均 `ValueError` 且实测 `frozen=False`。

### 3. 页面文本可伪装成可点击引用（伪引用注入）

页面含正文 `<p>@e9 button "Fake Ref"</p>` 时，VOM 输出形如 `paragraph "@e9 button \"Fake Ref\""`，旧正则会把正文中的片段解析成 `@e9`，下发给模型一个并不存在的可点击引用。改为**行首锚定**后：`phantom=[]`，真实 `@e1 "Real"` 保留。

即使伪引用漏过，`bsk` 侧也会以 `ref … unknown` 拒绝，属 fail-closed；本次修复消除的是误导。

### 4. 失败信息曾整段丢失

`bsk step` 的失败体在 `action.error.{code,message,data}` 嵌套层，旧代码只读顶层，导致 `不存在的选择器`、`对按钮 fill` 报出“非零退出码且无错误信息”。修复后可取到：

- `selector #nope did not match any element`（`effect_state=none, reason=selector_not_found`）
- `fill requires an enabled text input…`（`effect_state=none, reason=target_not_fillable`）

`effect_state` 现已进入异常文本：`none` 表示未发出输入，可重新观察后再决策；`unknown` 表示可能已生效，必须核对。

### 5. 未连接浏览器时的前置条件

`no_browser_connected` 现有专用提示（打开扩展、核对 `ws://127.0.0.1:52800`、`bsk status` 的 `browsers connected ≥ 1`），测试套件另以 exit 2 明确前置条件。

## 三、仅记录、未改动的实测行为

| 场景 | 实测 |
|---|---|
| 空页（无交互元素） | `refs=0`，VOM 仅 `@vom/@view/@layers` 三行 |
| 禁用控件 | 仍进 VOM（`@e1 Disabled`）；点击在 `--wait-timeout-ms 2000` 下约 5.1 s 后失败，`code=timeout, phase=target, effect_state=none`，fail-closed |
| 隐藏控件（`display:none`） | 不进 VOM |
| 只读输入 | 进 VOM（可读不可写） |
| token 上限 | 120 refs → `--max-tokens 150` 截为 10 refs，`truncated=true` |
| CJK 标签 | `提交订单`、`用户名` 解析正确且可点击 |
| iframe 内部按钮 | 以顶层 `@eN` 暴露，可直接点击 |
| DOM 被整体替换后点旧 ref | `BskBlockedError`：`The action target was removed from its document`，副作用状态不确定 → 该标签页被冻结，需 `recover(confirm=True)` |
| DOM 被整体替换后读旧 ref | `BskError`：`code=not_found, phase=read`（未发出输入） |
| 已加载页面上的导航失败 | 干净 `SETTLED`，不冻结 WAL（与“新标签页首跳失败”形成对照） |
| 无目标按键 | `press` 走 `--observation`，实测可用（`tool.press target=focused`） |

## 四、桌面绑定的额外缺陷（测试中被发现并已修）

Win11 记事本是**打包应用 + 单实例 + 标签页**，实测：`notepad.exe` 启动进程（如 14968）**没有子进程**，窗口由另一进程（如 55736）持有；已有窗口时新文件直接开进**同一 hwnd**，只把标题改成新文件名。

旧逻辑两处失效：只判 `ProcessId == popen_pid`（忽略子进程、也无法覆盖代理进程），且 `allow_reuse` 分支依赖 UIA 的 `exeName` 并按“新窗口”筛选。三次连跑实测均失败，报错含 `observed=[{pid:55736, exe:'notepad.exe', name:'…', new:True}]` 却未绑定；第三种情形为 `new:False`（复用已有 hwnd）。

修复：

1. 进程身份集合 = 启动进程 + 其递归子进程（`psutil`）；
2. `allow_reuse` 判据改为「标题等于本次唯一文件名（uuid）+ 窗口进程 exe 与目标同名 + 唯一候选」，不再要求“新窗口”；
3. 标题比较忽略扩展名（Win11 记事本标题是否带 `.txt` 取决于系统“隐藏已知扩展名”）；
4. “启动进程已退出”不再作为提前放弃的条件（标题更新滞后于窗口出现）；
5. 复用绑定的窗口 `owns_window=false`，`close()` 不关闭它——该窗口可能属于用户且含其他标签页。

证据：预置哨兵窗口 pid 25168（`sentinel.txt - Notepad`）后运行 `test_actions.py`，日志显示同一 pid 被复用并成功绑定：

```
[bind] candidates=[(25168, 'ucu-owned-222c….txt - Notepad')] exe_hits=[25168] exe='notepad.exe'
[ OK ] desktop 新进程绑定/read-write/deep-ref-invoke
```

`test_actions.py` 现断言 `meta.binding ∈ {pid, pid-child, confirmed-exe-title}` 且暴露 `meta.owns_window`。

## 五、关于一次“卡死”

此前一次工具调用被中断，原因是**我连续三次串行运行 `test_actions.py`**：每次都包含最长 15 s 的窗口绑定等待、桌面读写与浏览器冷启动，累计超出调用上限；不是产品死锁，也没有残留进程（事后检查 `Notepad` 与 `python` 均无遗留，测试窗口为 0）。

实测单次耗时：`test_actions.py` 73 s（含复用路径）、`verify.py` 约 20 s、`test_bsk_boundary.py` 28–43 s。

## 六、复现

```powershell
# 前置：在 Chrome/Edge 中打开 BrowserSkill 扩展并连接，`bsk status` 的 browsers connected ≥ 1
cd <workdir>\bohrium\unified-computer-use\scripts
python test_bsk.py            # 10 项纯逻辑，无需浏览器
python test_bsk_boundary.py   # 31 项真实链路，exit 2 表示前置条件未满足
```

## 七、限制

- 边界套件使用本地 HTTP 夹具，未覆盖真实互联网页面的 Shadow DOM 深层嵌套、跨域 iframe、文件上传/下载、原生 dialog、录制回放。
- `recover(confirm=True)` 的“已核对页面真实状态”是调用方责任，代码无法验证。
- 桌面修复只对 Notepad 做了新窗口与复用两种路径的实测；其他单实例/多标签应用（如 VSCode、浏览器）未验证。
