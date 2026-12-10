# 性能测试计划

## 目标与验收标准

沿用用户授权的“持续优化”，智能体细化本性能任务标准：

- [x] P1 可比性：有头本地启动与有头 CDP 各 n≥9，同一静态页面与独立 profile；记录初始化、首次导航和总耗时，不混用旧版有头/无头数字。
- [x] P2 动作覆盖：直接进程与 daemon 的 evaluate/snapshot/fill/read/click/press 各 n≥30，navigate/screenshot 各 n≥9；桌面 fill/read/snapshot 各 n≥30，启动 n=3；所有动作有结果正确性断言。
- [x] P3 证据完整：原始逐样本 JSON、汇总 CSV、可复现脚本和中文报告齐全；每类含 median/P95/mean/min/max，移动窗口不得关闭用户应用。
- [x] P4 结论审慎：计算新旧参考比值时明确旧数据来源及口径限制；报告不可外推的性能边界，不宣称未经横评的竞品优势。
- [x] P5 独立审查：最多 3 轮；数值与产物原文复核，独立批判无新问题后交付。

阻塞条件：浏览器/UIA 不可用、测试需要操作用户真实文档、无法安全终止任务自有进程；不为了达到速度指标牺牲正确性。

| # | 步骤 | 完成判据 | 状态 | 验证 |
|---|---|---|---|---|
| 1 | 环境、旧基线与测量口径 | Python/Edge/UIA 可用；旧记录和当前 handler 核对 | verified | A：doctor 已有成功记录；B：已读取 unified-agent-runtime/BENCH.md 和当前 browser/desktop/daemon/ucu 源码 |
| 2 | 实现可复现基准与静态夹具 | 固定元素页、独立 CDP 进程、唯一桌面窗口测试文件、逐样本保存与统计脚本完成 | verified | 第二轮夹具隐藏输入已在按钮之前，脚本实际执行跳过与 dispose；后续重跑 exit=0 |
| 3 | 启动、热路径、CLI、桌面实测 | 达到 P1/P2 样本数且断言全通过，退出码 0 | verified | A：第二轮样本与断言全部通过；direct_snapshot=618.317ms、daemon_snapshot=599.088ms；原值在 results/raw-results.json |
| 4 | 快照分阶段剖析与结果分析 | 确定 count/handle/visibility/metadata/dispose 的时间占比，报告要归因到实测 | verified | A：profile_snapshot.py 15次/组；nth总622.881ms，batch总303.749ms；handle获取343.997→44.234ms |
| 5 | 生成汇总/图与分析报告 | JSON/CSV/PNG/报告均存在；结果解释与各组样本一致 | verified | B：已复核原始样本、CSV 和 PNG；报告派生数值与本段输出匹配，首轮单独保存 |
| 6 | 交付路径与可复现检查（独立批判另列下节） | 脚本语法、统计断言、产物路径与末端限制齐全 | verified | A：主脚本、剖析脚本实际运行均 exit=0；B：报告未把原型当生产优化结果 |

## 第 1 轮审查

- 独立批判：P1–P4 全部通过；27 项统计与 P95 重算一致；确证问题是桌面异常缺 `finally` 关闭、CDP kill 后缺最终 wait。不是样本统计问题。
- 原始锚点：独立重算 CDP/local=0.345958（34.6%）、反向2.890525倍、原型降低51.2348%；报告中数值一致。
- 修改：新增 stop_process 统一清理；桌面每次启动/动作加 try/finally；新增 test_cleanup.py 注入实际桌面异常和 fake 强杀超时。
- 回归：cleanup-validation.json 证明异常仍传播且唯一测试窗口已关闭，强杀路径 terminate→timeout→kill→wait(5) 已执行。主基准与剖析待复核。

## 第 2 轮审查

- 原始信号：修复后主基准全部断言通过，direct/daemon snapshot=662.934/559.113ms，local/CDP total=1720.923/608.690ms，剖析原型730.033→358.297ms。
- 独立批判：无必须修复问题。27 组样本、CSV、报告四张表 all median/P95 一致；CDP/local=35.3700%、local/CDP=2.8273、原型降低50.9204%、桌面fill较旧记录增加0.3382%均复算正确；生产源码哈希一致。
- 清理核验：stop_process 包含终止、wait10、必要时kill、wait5；桌面 try/finally 覆盖导航与动作；注入实际 fill 异常后精确任务窗口已关闭。
- 修改需求：无。可选后续生产优化和更丰富证据链不构成本轮阻断。

## 终止结论

**达标收敛（第2轮无新问题），非预算耗尽。** A=主基准、剖析与清理失败注入均实测通过；B=27组中位数/P95及派生比例独立重算一致，报告四表、原样本和生产源码 SHA256 一致。生产代码未在本轮修改，批量句柄仅诊断原型，不能声称性能已完成优化。
