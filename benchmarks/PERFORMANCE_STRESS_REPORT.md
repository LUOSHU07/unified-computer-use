# 高强度性能验证报告（BrowserSkill 后端 vs 内置 Playwright）

日期：2026-12-10　|　验证等级：A（实际运行）＋B（bsk CLI/MCP 语义静态复核）

被测对象：`meta.driver="bsk"`（`scripts/drivers/bsk.py`）与内置 `Playwright` 浏览器驱动，同一统一协议、同一页面。
环境：Windows 11 10.0.26300；BsK 0.6.0 / protocol 2.0 / daemon `ws://127.0.0.1:52800`；Edge + BrowserSkill 扩展（有头真实浏览器）；Playwright headless 1280×720；Python 3.12.14；tiktoken `cl100k_base`。

## 一、结论摘要

1. **bsk 每动作往返 89–521 ms，Playwright 6–78 ms**（n=50，约 200 元素夹具）。倍数从 `screenshot` 的 4.1× 到 `evaluate` 的 82×；最常用的 `snapshot/click` 为 12.4× 与 12.7×。差异主要不来自页面规模，而来自链路结构（见第四节）。
2. **固定开销可量化**：`bsk` CLI 进程启动＋命名管道 IPC＋JSON 解析的底价为 **70.0 ms**（n=50，p95 96.0，sd 13.1）；`cooperate sync` 未变化快路径为 **115.5 ms**（n=50，p95 244.9）。二者合计已占 `read` 中位数（129.8 ms）的绝大部分。
3. **token 上 VOM 与无障碍树同量级；相对原始 DOM 的优劣取决于页面**：bsk VOM 526/2159 token，Playwright aria 全树 341/2109 token，站点自身 outerHTML 750/1799 token（同一 cl100k_base 分词）。40 元素页上 VOM 比站点 DOM 省 30%（526 对 750），约 200 元素页上 VOM 反而多 20%（2159 对 1799，因附带全部状态与文本节点）；但相对 bsk 实际读到的 DOM（含扩展注入，1727/2775），VOM 仍省 22%–70%。
4. **`--max-tokens 300` 是硬裁剪**：bsk 降到 256/273 token，但只剩 22/10 个可点击引用且 `truncated=true`。省 token 的代价是丢目标，必须按页面复杂度选预算。
5. **常驻 MCP 进程未证实更快**：`bsk_inspect{action:snapshot}` 中位数 841.2 ms（n=30，p95 3462.3，max 9879.4），比 CLI 路径的 316.9 ms **慢 2.7 倍**；两者返回载荷等价（7079 对 6960 字符），因此不是数据量问题，原因未定位。原先"消掉 70 ms 进程开销"的假设**未获支持**。
6. **bsk 的 `step` 自带动作后整页观测，是 token 的真实大头**：原始响应 1013/2816 token，本驱动裁剪后为 526/685 token。裁剪省 token，但模型看不到动作后状态，需另行 `snapshot` 补齐；这是一个明确的取舍，不是免费的优化。

## 二、方法与口径

| 项 | 设置 |
|---|---|
| 夹具 A `/small` | 1 输入框 + 48 按钮 + 8 隐藏输入；bsk 49 个 ref，Playwright 40 个（驱动上限） |
| 夹具 B `/real` | 10 导航链接 + 8 标签输入 + 3 下拉 + 6 复选 + 2 按钮 + 20 行表格（每行链接+按钮）+ 6 页脚按钮；bsk 75 个 ref |
| 页面提供 | 本地 HTTP 服务，两后端访问同一 URL、同一字节内容 |
| 预热 | 每项 5 次丢弃（screenshot 预热 5、n=10；observe/evaluate n=25；其余 n=50） |
| 计时 | `time.perf_counter()`，单位 ms，含驱动内解析与序列化 |
| 统计 | median / p95（最近秩）/ mean / sd / min / max |
| token | `tiktoken` `cl100k_base` 实际编码计数，非启发式估算 |
| 图像 token | 按 512×512 分块 ×170 估算（提供商相关，仅量级参考） |
| 漂移 | 快照样本按时间顺序前后两半比较中位数 |

漂移实测（快照前半 → 后半，ms）：bsk small 339.1 → 293.1，bsk real 364.4 → 283.3，Playwright small 14.0 → 11.1，real 25.9 → 25.1。未出现随时间劣化，后半略快，符合预热与浏览器缓存效应。

## 三、延迟结果（ms，n=50）

### 40 元素夹具

| 动作 | bsk median | bsk p95 | bsk max | PW median | PW p95 | PW max | 倍数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| snapshot | 315.4 | 603.1 | 913.9 | 11.9 | 21.8 | 36.8 | 26.5× |
| fill | 398.8 | 588.0 | 632.4 | 17.6 | 33.6 | 59.5 | 22.7× |
| click | 438.9 | 1034.3 | 1708.9 | 48.1 | 59.6 | 72.3 | 9.1× |
| read | 88.9 | 114.0 | 124.8 | 8.3 | 12.9 | 16.4 | 10.7× |
| observe | 165.3 | 197.9 | 262.7 | 13.7 | 16.1 | 17.8 | 12.1× |
| evaluate | 73.7 | 88.5 | 97.6 | 3.2 | 5.6 | 8.1 | 23.0× |
| screenshot | 303.5 | 385.4 | 385.4 | 60.6 | 72.9 | 72.9 | 5.0× |

### 约 200 元素夹具

| 动作 | bsk median | bsk p95 | bsk max | PW median | PW p95 | PW max | 倍数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| snapshot | 316.9 | 498.3 | 1533.5 | 25.6 | 35.8 | 72.6 | 12.4× |
| fill | 398.9 | 982.9 | 1129.9 | 11.7 | 15.6 | 18.5 | 34.1× |
| click | 520.7 | 757.8 | 1359.0 | 41.1 | 55.8 | 66.3 | 12.7× |
| read | 129.8 | 249.2 | 291.0 | 6.0 | 10.5 | 12.7 | 21.6× |
| observe | 375.8 | 678.4 | 681.4 | 24.4 | 27.3 | 29.8 | 15.4× |
| evaluate | 163.7 | 375.9 | 412.4 | 2.0 | 3.4 | 4.0 | 81.9× |
| screenshot | 317.8 | 445.0 | 445.0 | 77.7 | 83.3 | 83.3 | 4.1× |

`navigate`（会话建立 + 首跳 + settle）实测 bsk **2321 ms / 2481 ms**，Playwright **209 ms / 231 ms**，属每会话一次性成本。

### 与既有记录的差异

本报告 40 元素夹具 snapshot 中位数为 **315.4 ms**；`PERFORMANCE_REPORT.md` 第九节记录的是 **184.6 ms**。差异来自夹具规模不同（当时为 1 输入 + 3 按钮、仅 4 个 ref；本次为 49 个 ref），不是回归。两次都未改变驱动实现。

## 四、延迟分解

以 `read` 为纯往返基准（不产生 VOM、不 settle）：

```
read 129.8 ms  ≈  70.0 ms（CLI 进程+IPC 底价） + 约 60 ms（daemon→WS→扩展→CDP 往返）
snapshot 316.9 ≈  70.0 + 约 247 ms（VOM 捕获/渲染/序列化）
click 520.7    ≈  70.0 + 动作执行 + post-settle 重观测
cooperate sync 115.5（未变化快路径，含 70 ms 底价 → 净 45 ms）
```

四项可核查的事实：

1. **进程底价 70.0 ms（p95 96.0）**：`bsk status --json` 的完整子进程调用，不含任何浏览器动作。
2. **`cooperate sync` 未变化路径净开销约 45 ms**：它比 `read` 便宜，是因为不做 DOM 采样；但若每步都调用，会与 `read` 同量级叠加。本驱动只在 `open` 之后和人工交还后同步，不在每动作前调用。
3. **`evaluate` 的 82× 不是链路慢**：Playwright 的 `evaluate` 是进程内 CDP 直连（2.0 ms，无 I/O），bsk 走 CLI→daemon→WS→扩展→CDP 并加 70 ms 进程开销（163.7 ms）。这是"每动作一个进程 + 四跳"的必然结果。
4. **`screenshot` 倍数最小（4.1×）**：PNG 编码在两侧都占主导（77.7 对 317.8），链路开销被摊薄。

## 五、常驻 MCP 探针（假设检验：未通过）

| 项 | 实测 |
|---|---|
| `bsk mcp` 工具数 | 11 个分组工具（`bsk_session/page/inspect/interact/plan/tabs/assist/ledger/debug/video/record`） |
| `initialize` | 30.9 ms（server: browser-skill 0.6.0） |
| `bsk_session{open}` | 3708 ms |
| `bsk_inspect{snapshot}` n=30 | median **841.2**，p95 3462.3，mean 1274.9，sd 1720.5，max 9879.4 |
| 返回载荷 | 7079 字符（3 个 content block，VOM 在独立块） |
| 对照 CLI `snapshot` | 316.9 ms，6960 字符 |

结论：**"用常驻进程消掉 70 ms 进程开销"的假设未获支持**——本配置下 MCP 路径比 CLI 慢 2.7 倍，且尾部极差（最长 9.9 s）。载荷大小相近，说明不是传输量导致；`bsk_inspect` 与 CLI `snapshot` 是否做了不同的额外工作，需在 MCP server 侧加测点才能定论，本报告不做推测。

## 六、token 消耗（cl100k_base 实测）

![token 成本](results/stress-tokens.png)

| 观察形式 | 40 元素夹具 | 约 200 元素夹具 | refs/lines |
|---|---:|---:|---|
| bsk VOM（不截断） | **526** | **2159** | 49 / 75 refs |
| bsk VOM `--max-tokens 300` | 256 | 273 | 22 / 10 refs，`truncated=true` |
| Playwright aria 全树（未截断） | 341 | 2109 | 49 / 238 行 |
| Playwright 驱动 snapshot（40 ref 上限） | 317 | 322 | 40 / 40 refs |
| 站点自身 outerHTML | 750 | 1799 | — |
| bsk 读 outerHTML（含扩展注入） | 1727 | 2775 | — |

关键判读：

1. **同口径下两者同量级**：bsk VOM 在 40 元素夹具上比 Playwright aria 全树多 54%（526 对 341，因 bsk 附带 `[empty]/[filled] ="v"` 等状态与文本），在 200 元素夹具上基本持平（2159 对 2109，+2.4%）。
2. **VOM 相对 DOM 不是无条件更省**：40 元素页 526 对 750（省 30%），200 元素页 2159 对 1799（多 20%）——VOM 把可见文本与控件状态都带上，页面文本越密，相对 DOM 的优势越小。但**相对 bsk 实际能读到的 DOM**（含扩展注入 1727/2775），VOM 始终更省（省 70%/22%），这才是可操作的口径。
3. **Playwright 的 322 token 是"看得少"换来的**：驱动上限 40 个 ref，200 元素页面只暴露 40 个目标；bsk 给 75 个。
4. **不要把 `bsk evaluate outerHTML` 当 DOM 读**：扩展会注入 `wxt-shadow-root-document-styles` 等节点，同一页面字符数 5948 对站点自身 2242，token 1727 对 750（2.3×）。要读 DOM 语义应走 VOM。
5. **变化快路径极省**：未变化时的响应为 bsk **23** token、Playwright **52** token，相对全量 2272/1686 与 4935/1683 低一到两个数量级。
6. **单步动作载荷可忽略**：`{"type":"click","target":"@e12"}` 11 token，`fill` 15 token，`snapshot` 5 token。

### 10 步任务投影（由实测单步尺寸推导，非独立测量）

| 组合 | A：每步全量重读 | B：首次全量 + 9 次未变化快路径 | 节省 |
|---|---:|---:|---:|
| small / bsk | 22 720 | 2 479 | 89.1% |
| small / Playwright | 16 860 | 2 154 | 87.2% |
| real / bsk | 49 350 | 5 142 | 89.6% |
| real / Playwright | 16 830 | 2 151 | 87.2% |

**限定**：B 只在页面确实未变化时成立。真实任务里点击通常改变页面，此时必须付一次新的全量观察——bsk 的 `step` 已经把这份观测放在同一次响应里（原始 1013/2816 token），本驱动裁剪到 526/685 token，因此要么多花 token 直接拿动作后状态，要么再发一次 `snapshot`。

## 七、工程含义

1. **延迟瓶颈不在驱动**。一个 10 步任务，bsk 侧驱动往返合计约 3–5 s；相比之下模型推理本身是数量级更大的开销。把驱动压到 Playwright 的 0.2 s 级，对端到端任务时间的影响很小。
2. **真要降延迟，只有三条路**：①合并动作用 `bsk plan`/`recipe`（一次调用多步，消除每步 70 ms 进程与 sync 开销）；②减少 `cooperate sync` 频次；③放弃扩展链路直连 CDP——代价是丢掉真实登录态与人工接管能力，与产品定位冲突。
3. **token 的杠杆是"变化快路径 + 截断预算"**，不是换后端：VOM 与 aria 全树同量级。`--max-tokens 300` 会把可用目标从 75 砍到 10，复杂页面上等于不可用。
4. **MCP 不是性能路径**（本配置实测更慢），但它是**集成路径**：11 个分组工具覆盖 session/page/inspect/interact/plan/assist/ledger，接入 MCP 客户端的价值在协议兼容，不在速度。

## 八、限制

- 两后端的页面尺寸不同（bsk 2310×1055 真实窗口含 DPI 缩放，Playwright 1280×720），`screenshot` 延迟与图像 token **不可直接比较**。
- 单机、单浏览器、单会话；未测多标签并发、远程配对模式、跨机。
- token 以 `cl100k_base` 计；其他模型分词器会有差异，绝对值不可跨模型搬运。图像 token 为分块估算。
- 未测长时间稳定性（>10 min）与内存曲线；`max` 列的 1.5 s / 9.9 s 尾部异常未定位成因。
- MCP 只测了 `bsk_inspect{snapshot}`；`bsk_interact`、`bsk_plan` 的常驻开销未测。

## 九、复现

```powershell
cd <workdir>\bohrium\unified-computer-use\benchmarks
# 阶段（每次一个命令，避免长调用）
python bench_stress.py --stage spawn     --n 50
python bench_stress.py --stage bsk-small --n 50
python bench_stress.py --stage bsk-real  --n 50
python bench_stress.py --stage pw-small  --n 50
python bench_stress.py --stage pw-real   --n 50
python bench_stress.py --stage sync      --n 50
python bench_stress.py --stage tokens            # token 消耗
python plot_stress.py                            # 图 1、图 2
```

原始统计量：`results/stress-spawn.json`、`stress-bsk-small.json`、`stress-bsk-real.json`、`stress-pw-small.json`、`stress-pw-real.json`、`stress-sync.json`、`stress-mcp.json`、`stress-tokens.json`、`stress-tokens-compare.json`。

![延迟对比](results/stress-latency.png)
