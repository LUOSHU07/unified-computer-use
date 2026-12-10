# unified-computer-use 性能测试报告

日期：2026-11-25　|　验证等级：A（实际运行）＋B（源码/数字静态复核）

> **2026-12-10 更新**：snapshot 已从"逐元素 ElementHandle"改为 `aria_snapshot(mode='ai')` + `get_by_ref` 惰性重解析。同夹具（SHA256 `b61c52bc…`）n=15 实测 snapshot 中位数 **12.370 ms**（旧 direct 662.934 ms，约 54 倍）、fill 11.504 ms、click 48.683 ms，点击计数回读 15/15 正确。下方"结论摘要 1"中的 662.934 ms 为改动前的历史基线，不再代表当前实现。
>
> **2026-12-10 更新 2**：新增 BrowserSkill(bsk) 浏览器后端（`meta.driver="bsk"`），驱动真实登录态浏览器。实测延迟与分解见第九节；与内置 Playwright 后端同机量级对比为 snapshot ≈15×、fill ≈29×、click ≈10×（非同页非受控对照）。

## 一、结论摘要

1. **首要性能问题在浏览器 snapshot，而不是所有浏览器动作。** 当前 40 个 `@eN` 引用的快照中位数为 direct **662.934 ms**、daemon **559.113 ms**；旧版记录的 3.7 ms 已不能代表当前实现。剖析表明，逐个元素进行 Playwright 获取、可见性检查和元数据读取是主要耗时来源。
2. **批量获取 ElementHandle 是值得优先验证的优化。** 同一固定页面上的诊断原型由逐项策略的 **730.033 ms** 降至一次的 **358.297 ms**，减少 **50.9%**。该数字来自 `profile_snapshot.py` 的测试原型，**尚未写回生产代码**，不能当成已经完成的优化。
3. **有头接管 CDP 减少了启动成本。** 初始化＋首次导航的总耗时，本地新启动 **1720.923 ms**、CDP **608.690 ms**；后者中位数为前者的 **35.4%**（本地总耗时中位数约为 CDP 的 **2.83 倍**）。此结果只属于当前 Windows/Edge 和同一静态页面，不外推为日常动作或跨工具性能优势。
4. **daemon 指令较快，但每次启动 CLI 客户端成本明显。** loopback `call` 在 evaluate/press/fill/read/click 上的中位数约 4.575–49.571 ms（snapshot、导航和截图分开列示），`ucu call --json` 则 **947.263 ms**，新增成本主要是新 Python 进程与协议客户端启动。连续动作应复用 daemon/客户端，而不是重复启动 CLI。
5. **桌面 ValuePattern.SetValue 仍是主要固定成本。** 当前桌面写入 **520.354 ms**，与旧记录 518.6 ms 接近；应提交完整文本，避免每字符执行一个协议动作。桌面启动约 **3.77 s**，同样应复用绑定窗口。

## 二、环境与测量口径

- Windows 11 10.0.26300；Python 3.12.14；本机 Edge；Playwright/uiautomation。
- 使用当前工作副本代码；SHA256 见 `results/raw-results.json` 的 `environment.code_sha256`。
- 固定 data URL 页面：1 个可见输入、48 个可见按钮、8 个隐藏输入，快照输出上限 40；夹具 SHA256 为 `b61c52bc157882ce4694f7aa02e9280ccf70641eb056a613131abe43241e246d`。
- 新启动与 CDP 均为**有头**模式，各 9 次、交错执行。`init` 不含首次导航，`total` 含首次导航，不含后续关闭时间。
- `direct`：进程内 UnifiedRuntime，经 CDP 操作测试专用浏览器；`daemon`：另一个测试专用有头浏览器，loopback TCP 每次调用保存实际响应。二者不是同一进程，故小差距不作精细因果比较。
- 浏览器常规动作 30 次；navigate 10 次（含初始化首次导航）；截图与 CLI 各 9 次；桌面启动 3 次、其余动作 30 次。
- 所有统计均来自 `time.perf_counter_ns`；P95 为最近秩百分位。n=9 时 P95 等于该组最大值，不应被解释为生产服务长期尾部保证。
- 快照返回 40 个 ref、点击检查实际页面计数、读写检查回读值、截图检查文件；脚本只有达到全部样本数和断言后才写出成功汇总。

> **口径提示（勿读成日常性能）**：本文的浏览器数据来自 `run_benchmark.py`，每轮**新开隔离 profile 的有头窗口**，多轮会连续弹窗。它与日常使用中复用既有窗口的通道（bsk/CDP 接管）不是同一条件，两者数字不可直接对比。日常通道的实测见 `benchmarks/results/TOKEN_LOG.md` 的 bsk 段落。

![性能汇总](results/performance-summary.png)

## 三、启动与 CDP 接管（ms，n=9）

| 阶段 | 有头本地新启动 median | 新启动 P95 | 有头 CDP median | CDP P95 |
|---|---:|---:|---:|---:|
| 初始化 init | 1530.711 | 1974.383 | 511.713 | 635.652 |
| 首次导航 | 218.899 | 550.599 | 85.569 | 786.894 |
| **合计 total** | **1720.923** | **2172.190** | **608.690** | **1422.551** |

**解释**：CDP 的实得收益是复用已启动浏览器运行时和会话，减少新进程启动成本；它并不减少后续每次 DOM/UIA 动作本身的实现成本。首轮完整测试也观察到 CDP 总耗时中位数更低（943.106 ms 对 2086.982 ms），但首轮冷启动 P95 达 5205.469 ms，本轮 CDP 首次导航 P95 也达到 786.894 ms，显示冷启动和连接阶段存在波动，方向性结论应以多次中位数而非单个最快样本表述。

## 四、浏览器热动作（ms）

| 动作 | direct median | direct P95 | daemon median | daemon P95 |
|---|---:|---:|---:|---:|
| evaluate | 2.730 | 5.039 | 4.575 | 26.914 |
| press | 8.512 | 16.690 | 10.555 | 25.026 |
| fill | 15.705 | 18.948 | 17.168 | 37.935 |
| read | 16.441 | 20.983 | 17.684 | 27.128 |
| click | 47.669 | 55.230 | 49.571 | 66.731 |
| **snapshot** | **662.934** | **801.674** | **559.113** | **690.788** |
| navigate | 78.489 | 94.845 | 362.590 | 542.615 |
| screenshot | 109.456 | 121.275 | 88.927 | 168.765 |
| CLI evaluate（新增子进程） | — | — | **947.263** | **1153.461** |

其中 click、evaluate 与旧记录的 46.8 ms、2.1 ms 接近。navigate 在 direct 和 daemon 之间有较明显差异，但两组位于不同浏览器运行环境，不能仅据此归因于 loopback daemon；需要同浏览器、同页面的受控复测才能作机制判断。

## 五、snapshot 瓶颈剖析

另一组有头 CDP 测试进程中，生产 `_snapshot()` 的 15 次中位数为 **698.202 ms**，与完整基准的 direct **662.934 ms** 同量级。以下剖析原型每阶段 15 次；不构造完整 Ref 文本，因此用于比较各操作成本，不把阶段总和当成完整动作的精确等于值。

| 阶段 | 逐个 locator/元素获取（median，ms） | 一次批量 ElementHandles（median，ms） |
|---|---:|---:|
| 释放上一轮保留句柄 | 26.805 | 23.372 |
| locator.count | 2.809 | 已包含于批量路径 |
| 元素句柄获取 | **394.731** | **49.586** |
| 逐个可见性检查 | **198.101** | **188.401** |
| 逐个元数据 evaluate | **88.332** | **73.890** |
| 部分未用句柄释放 | 6.618 | 12.471 |
| **原型总计** | **730.033** | **358.297** |

**诊断**：当前 `_snapshot()` 对 locator 中每个位置分别取得 handle、检查可见性并读取元数据，造成大量小往返。一次批量取得句柄可将 acquisition 成本明显降低，但保留句柄、DOM 失效、隐藏元素和未遍历句柄的释放语义仍须保持一致；批量原型仍约 0.36 s，不是最终优化结论。

**建议的下一步**：单独发起生产代码优化任务，以“批量获取＋必要的批量元数据/可见性读取”为候选，复用当前 `@eN` 正确性、旧引用错误、句柄释放、daemon/CDP 和本基准，比较修改前后的同版本同机数据。不能为了恢复旧版 3.7 ms 退回按 DOM 序号重查的误点风险。

## 六、桌面 UIA（ms）

| 动作 | median | P95 | n |
|---|---:|---:|---:|
| 启动并精确绑定任务文档窗口 | 3773.490 | 3779.239 | 3 |
| fill / ValuePattern.SetValue | **520.354** | **529.914** | 30 |
| read / ValuePattern.Value | 17.948 | 26.976 | 30 |
| snapshot / 递归 UIA | 115.492 | 168.709 | 30 |

桌面写入与旧 518.6 ms 只差约 0.3%，提示这里主要是该应用 UIA 写入的固定开销，而非本轮浏览器修改引入的变化。测试只关闭任务自有、精确绑定的新窗口，没有批量结束用户 Notepad。独立审查指出的异常清理遗漏已修复：桌面用 `try/finally` 关闭自有窗口，测试进程强杀后会最终 `wait`；失败注入证据见 `results/cleanup-validation.json`。

## 七、与旧记录、其他工具的关系及限制

- 旧记录来自 `<workdir>/bohrium/unified-agent-runtime/BENCH.md`，代码版本、页面及有头/无头条件不完全相同。当前 snapshot 相对旧 3.7 ms 的比值是**显著异常和优化信号**，不是严格受控跨版本测量。
- 本轮没有安装或同场运行 agent-browser、Playwright CLI、browser-use、UFO、UiPath，故**没有**跨工具优劣或速度倍数结论。
- 未测真实互联网导航、Shadow DOM/iframe、不同快照元素规模、视觉模型推理、内存/CPU 长期曲线、真实 Office/科研应用。桌面结果只对应 Windows Notepad 的任务文档路径。
- 批量句柄原型未替代现有生产代码；起进程数、元素复杂度与用户机器负载变化都会影响结果。生产修改后必须重跑基准，不可以将原型数值写入产品能力声明。

## 八、产物与复现

- 主脚本：`run_benchmark.py`；快照剖析：`profile_snapshot.py`。
- 原始逐样本与代码散列：`results/raw-results.json`。
- 汇总：`results/metrics-summary.csv`；图：`results/performance-summary.png`。
- 阶段剖析：`results/snapshot-profile.json`；首轮对照：`results/raw-results-first-pass.json`。
- 异常清理及清理前数据：`results/cleanup-validation.json`、`results/raw-results-pre-cleanup-fix.json`；主脚本/剖析已经在修复后重跑，报告按最新结果更新。

```powershell
cd <workdir>\bohrium\unified-computer-use\benchmarks
python test_cleanup.py
python run_benchmark.py
python profile_snapshot.py
```

脚本退出码 0 只表示测量和正确性断言完成，不代表快照已达性能目标、全应用适配完成或原型已合并。

## 九、BrowserSkill(bsk) 后端实测（2026-12-10，等级 A）

环境：BrowserSkill `bsk 0.6.0`（protocol 2.0），daemon 常驻于 `ws://127.0.0.1:52800`，扩展连接真实登录态浏览器。适配器 `scripts/drivers/bsk.py` 把统一协议动作委托给 `bsk` CLI（每动作一个独立子进程）。页面为本地 HTTP 表单页（1 textbox + 3 button）；n=15（observe n=10、screenshot n=5）。点击计数回读 `window.c = 15/15`，证明动作真实落点而非仅返回成功。

| 动作 | median(ms) | p95(ms) | 说明 |
|---|---:|---:|---|
| open（会话建立+navigate+settle） | ≈2752 | — | 每会话一次性，冷 |
| snapshot | 184.6 | 313.2 | VOM 捕获 + ref map |
| observe | 230.6 | 578.9 | VOM + 感知探针 |
| fill `@e1` | 331.0 | 423.4 | 动作 + post-settle 重观测 |
| click `@e2` | 479.0 | 760.0 | 动作 + post-settle 重观测 |
| read `@e1` | 89.2 | 112.6 | 被动 DOM 读取 |
| screenshot | 783.8 | 811.4 | PNG 捕获 + 编码 |

**延迟分解**：`bsk status` 子进程底价 median **55 ms**（CLI 进程 spawn + 命名管道 IPC + 解析输出），是每次动作的固定开销；其余为 CLI → daemon → WebSocket → 扩展 → CDP 的真实浏览器往返、VOM 捕获，以及 `step` 的 post-settle 重观测。read 的 89 ms 最接近"纯往返底价"，snapshot/observe 多出约 100–150 ms 的 DOM/VOM 捕获，step 多出动作执行与 post-settle。

**与内置 Playwright 后端同机量级对比**：snapshot 184.6 对 12.4 ms（约 15×）、fill 331 对 11.5 ms（约 29×）、click 479 对 48.7 ms（约 10×）。差距来自三处结构性差异：①每动作一个独立 CLI 进程（约 55 ms）；②CLI→daemon→WS→扩展→CDP 多跳；③`step` 每次返回 post-settle 观测（Playwright 的 click/fill 不返回动作后状态）。换 `bsk mcp`（stdio 常驻进程）可消掉①，②③是"驱动真实登录浏览器并返回动作后状态"的固有成本。两组并非同页面同浏览器的严格受控对照，以上比值只作量级参考，不作跨工具优劣结论。

复现：`benchmarks/benchmark_bsk.py`（需 `bsk` daemon 与扩展已连接）。
