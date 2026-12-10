# 任务计划与追踪

## 目标

在既有统一 JSON Action/Observation 协议上，持续提升浏览器与 Windows 软件适配的真实性、可靠性与可验证性；复用成熟浏览器路线的经验，不虚称已达到通用 Computer Use 或企业 RPA 水平。

## 验收标准（Phase 0；用户授权持续优化，由智能体细化）

- [x] C1 回归可靠：`verify.py`、动作覆盖测试、CDP 接管测试、daemon 测试均实际运行并 exit=0。
- [x] C2 文档与实现一致：所有标为“已支持”的动作都有可执行 handler 和验证；`observe` 等预留能力明确标注，不以协议存在冒充功能完成。
- [x] C3 桌面定位与窗口安全：快照 `@eN` 与实际解析共用同一控件池；新启动窗口优先按进程身份绑定；自检不得批量杀掉用户已有的 Notepad/浏览器。
- [x] C4 客观资料对照：竞品分析覆盖结构化浏览器、浏览器智能体、通用视觉 Computer Use、Windows 智能体、企业 RPA 五类；引用 2026 年官方资料；本机实测与外部声明分开，不写无同场实验的倍速结论。
- [x] C5 交付一致：工作副本、安装副本与 GitHub 暂存副本的关键文件 SHA256 一致，文档记录剩余限制。

迭代轮次上限：3 轮　|　阻塞请示条件：新增软件采购/许可变更、需操作真实用户账号或数据、需扩大支持范围到未验收应用、资源或权限不可用。

## 分步计划

| # | 步骤 | 完成判据 | 状态 | 验证记录 |
|---|------|----------|------|----------|
| 1 | 基线、官方资料与实现差距审计 | 明确动作实现数、定位风险、危险测试与文档失配，均有文件/命令证据 | verified | A:ucu run read/press 均 exit=1，错误为 browser driver 不支持；B:desktop.py 两套控件池、verify.py:32 批量 taskkill；doctor 成功 |
| 2 | 修正浏览器动作和桌面定位/窗口绑定 | 浏览器 read/press 实测；桌面 @eN 不再双重枚举错位；不再批量 taskkill Notepad | verified | A:首轮 PID 策略失败；探针显示新窗口复用旧进程；改为窗口差集后 test_actions exit=0 |
| 3 | 新建协议/动作/桌面回归测试并修复 | 测试 exit=0，覆盖预留动作明确报错、ref 一致、桌面读写、无需杀用户进程 | verified | A:test_actions.py 3/3 exit=0；原 verify.py 完整回归 VERIFY OK，exit=0 |
| 4 | CDP 与 daemon 回归 | 两测试 exit=0，CDP 断开浏览器仍存活 | verified | A:daemon exit=0；CDP 首次因测试 UTF-8 解码失败，改字节容错后 exit=0，断开浏览器存活=True |
| 5 | 更新协议文档、SKILL、README 与竞品资料 | 能力表与代码逐行一致；增加官方资料对照和限制说明 | verified | B:逐表核对 driver handler；新增 references/market-comparison.md（8 类代表官方链接、实测/声明/未验证分栏） |
| 6 | 同步三副本、交付终验（独立批判另列 Phase 3） | 哈希一致；终验 exit=0 | verified | B:7 个关键文件三副本 SHA256 前缀一致；A:test_actions 4/4、verify、daemon、CDP 均 exit=0 |

## 整体审查记录（Phase 3，每轮一节）

### 第 1 轮

- 验收标准核验：C1/C4/C5 通过，C2/C3 不通过；其余实际缺陷阻断当时交付。
- 原始信号摘录：test_actions 4/4、verify、daemon、CDP 均 exit=0；但独立审查指出测试未覆盖陈旧引用 read、正向 click、缺依赖 doctor 与 Notepad 恢复会话。
- 独立批判者意见：发现 read 吞异常、窗口差集竞争、ElementHandle 未释放、role+name 语法无效、桌面快速开始无绑定、doctor 恒真六个实质问题，以及 UIA 异常路径测试不足。
- 反驳意见：接受上述确证问题；窗口身份无法仅靠“新出现”判断，需 PID 优先，进程复用/启动器转交必须显式允许，测试再以唯一任务文档的精确窗口名限定所有权。
- 修改清单（Phase 4）：
  1. browser：read 不再吞异常；@eN 显式 dispose；限量逐元素取 handle；实装 `role=button name=保存`；保留导航失效。
  2. desktop：PID 优先；进程复用/启动器转交需 `allow_reuse` 且 exe 名匹配；新增 `args`/`window_name` 隔离参数。
  3. test/verify：不再启动空白 Notepad；改用唯一文件名＋精确窗口名，防止操作 Notepad 恢复的用户 `ReadMe.txt`。
  4. doctor：任何 MISSING 均 ok=false、exit=1；verify 同步检查全部检查项。
  5. 文档：修正桌面跨进程示例、role 语法、启动/恢复会话和人工授权边界。
- 修改后原始信号：test_actions 5/5 exit=0（含正向 click、外部导航陈旧 read、UIA ValuePattern 负例、doctor 缺依赖负例）；verify VERIFY OK exit=0；daemon/CDP exit=0；三副本 8 个关键文件哈希一致。

### 第 2 轮

- 验收标准核验：待执行。
- 原始信号摘录：修改后 test_actions 5/5、verify VERIFY OK、daemon/CDP 均 exit=0；No taskkill；测试只绑定任务自有唯一文档窗口。
- 验收标准核验：C1–C5 全部通过，无确证必须修复问题。
- 原始信号摘录：修改后 test_actions 5/5、verify VERIFY OK、daemon/CDP 均 exit=0；No taskkill；测试只绑定任务自有唯一文档窗口。
- 独立批判者意见：doctor 局部导入补丁真实有效；dispose 不释放在用新引用；read 异常不再吞没；精确 window_name＋新 HWND＋进程身份排除恢复文档；竞品与哈希核验通过。
- 反驳意见：无需新增反驳；接受“无确证问题，无需修改或追加增强”的审查结论。
- 修改清单（Phase 4）：无。恢复原验证集后仍通过，达到收敛条件。

## 终止结论

**达标收敛（第 2 轮无新问题），非预算耗尽。** 验证证据：A=test_actions 5/5 exit=0、verify VERIFY OK exit=0、daemon/CDP exit=0；B=三副本 8 个关键交付文件 SHA256 一致、官方资料与协议源码逐项核对；独立审查两轮，最后 C1–C5 全部通过。

发布：本地 commit `ab58f4d`；Git HTTPS 两次失败后改用 GitHub GraphQL，以预期远端头防并发覆盖，发布远端 commit `0e987bcd80fb3f7819fc7df891e3af9c566b93f9`。9/9 文件回读 SHA256 与本地一致。未对本地仓库执行 fetch/reset，两个提交号属于同一父提交上的等价文件改动，不能混称同一 commit。
