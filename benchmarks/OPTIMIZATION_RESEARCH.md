# snapshot 与 UIA 优化：文献、平台机制及本机原型评估

日期：2026-11-25　|　范围：仅研究、性能原型，不修改生产驱动

## 结论

存在比“逐元素保存 40 个 ElementHandle”更合适的路径：**一次页面内批量枚举可见性与元数据＋快照命名空间短 ID＋动作时 Locator 重解析**。

在当前固定页面上，该方法原型 snapshot 中位数 **6.251 ms**，当前生产实现 **670.261 ms**；同轮批量句柄原型为 **340.738 ms**。Locator 执行 fill/click 与当前句柄动作仍在同量级。DOM 重排、元素替换、重复短 ID、CSS 隐藏元素四项原型检查通过。

这仍是**原型结果，不是生产性能承诺**。短 ID 会向 DOM 添加属性，必须解决框架属性复制、MutationObserver 联动、样式/语义副作用和导航失效，才能考虑合入。

## 1. 文献与平台资料支持什么

| 资料 | 原文证据 | 对本项目可用的启示与边界 |
|---|---|---|
| [BrowserGym Ecosystem，de Chezelles 等，2025](https://doi.org/10.48550/arXiv.2412.05467) | 向 DOM/AXTree 注入逐元素唯一 `bid`，后续动作用 `click(bid)`、`fill(bid)` 等引用，并保留可见性、bbox 等属性 | 支持“短 ID 定位”作为可执行协议设计；它没有为本项目报告毫秒级 snapshot 优化效果。 |
| [Playwright Locators](https://playwright.dev/docs/locators) | Locator 在每次动作前重新查找当前 DOM 元素，并提供自动等待/重试 | 动作时重新解析短 ID 可保留 Playwright 的动作语义；不能退化为 DOM 下标 `nth(i)`。 |
| [Playwright ElementHandle](https://playwright.dev/docs/api/class-elementhandle) | 官方不推荐优先使用 ElementHandle；其会阻止元素垃圾回收直到 dispose 或导航 | 与当前剖析中大量 handle 创建、维护和释放成本相吻合；不推荐不等于 API 不可用，现有实现可作为兼容回退。 |
| [Enomoto 等，2026，预印本](https://doi.org/10.48550/arXiv.2605.29397) | 其经任务集优化的程序式观察裁剪在 WorkArena 每步延迟 65.7→30.2 s，保留 84% 成功率；WebLinx 3.1 倍，保留 89%；LLM 式裁剪本身可能增加延迟 | 优先确定性、程序化观察裁剪；论文结果针对完整 LLM 智能体且损失部分成功率，不能换算成驱动层 snapshot 延迟。 |
| [Signal-Driven Observation，Gaur 与 Lane，2026，预印本](https://doi.org/10.48550/arXiv.2606.06708) | 提出 URL 跳转、新交互元素、动作失败、外部 DOM 事件触发重观察；作者明确说明**没有实验** | 可作为“减少无变化全量快照”的待验证架构，不是已证明的提速方法；缓存必须能显式刷新。 |
| [Microsoft UIA Caching](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-cachingforclients) | 官方支持按 TreeScope/Filter 批量缓存属性和控件模式，减少跨进程逐属性调用；缓存可随 UI 事件更新 | 桌面 snapshot 的直接平台优化依据。`AutomationElementMode_None` 的只缓存引用不能执行 Invoke；需要动作的对象应保留完整引用。 |

补充背景：[AgentOccam，Yang 等，ICLR 2025](https://doi.org/10.48550/arXiv.2410.13825) 表明简化观察/动作空间可改善网页智能体任务表现，但该结果主要涉及模型与任务成功率，不替代执行层测量。

## 2. 本机同场原型

脚本：`prototype_reference_strategies.py`；原始结果：`results/reference-strategy-prototype.json`。三种策略在同一测试浏览器、同一 40-ref 静态夹具上轮换，各 15 次，动作回读/点击计数均验证。

| 策略 | snapshot median | snapshot P95 | fill median | click median |
|---|---:|---:|---:|---:|
| 当前逐元素句柄 | 670.261 ms | 986.146 ms | 7.976 ms | 36.396 ms |
| 一次批量句柄 | 340.738 ms | 540.932 ms | 7.743 ms | 35.263 ms |
| **一次 JS＋短 ID＋Locator** | **6.251 ms** | **21.974 ms** | **8.390 ms** | **39.191 ms** |

解释：短 ID 原型把逐个 Playwright 往返变成一次页面内枚举。其 snapshot 相对当前中位数约快 **107 倍**，但原型未实现生产完整 Ref 文本与所有异常路径，不应把 107 倍作为交付后的确定提升。click/fill 的主要成本在动作本身，不随快照方法同比例下降。

正确性原型通过：

- `visibility:hidden` 元素不进入引用表；
- DOM 重排后仍定位带同一短 ID 的节点，而非当前 DOM 下标；
- 不带短 ID 的替换节点不会被旧引用继续操作；
- 人为重复短 ID 时，Playwright 严格性错误拒绝歧义点击。

## 3. 推荐的生产候选设计

### P0：浏览器短 ID＋Locator

1. 每次 snapshot 生成新的不可预测命名空间；一次 `page.evaluate` 批量完成选择器遍历、边界框与 CSS visibility 检查、元数据读取和短 ID 绑定。
2. `Ref.extra` 保存短 ID 对应 Locator；`@eN` 不保存 40 个 ElementHandle。动作前由 Playwright 重新解析，禁止用 `first()` 吞掉重复 ID。
3. 导航、重快照与驱动关闭时清理映射；只清理本实例、本次命名空间的属性，不能删除页面已有或他人标记。
4. 对短 ID 属性变更设置观察器排除规则，避免“打标记”自身触发无限失效循环。
5. 对框架复制属性、MutationObserver 副作用、同 id 克隆、Shadow DOM/iframe 建立测试。任何身份不确定时明确要求重快照，不能猜元素。

**回退方案**：当前 ElementHandle 路径保留为 `meta.ref_mode=handle` 的兼容选项；新路径必须经显式性能与正确性验收后逐步成为默认，而不是立即替换。

### P1：事件驱动的快照版本

- 用 `framenavigated`、动作失败和相关 DOM 变化建立 snapshot version/dirty 状态；未变化时允许复用最近结果。
- 不用“URL 没变”证明 DOM 未变；SDO 的信号并不完备。
- 语义校验仍需按需执行，例如 fill 后读回；缓存不能代替实际动作结果。
- 在 API 中区分 `snapshot full` 与 `snapshot cached/diff`，避免调用方误把缓存当实时界面。

### P1：原生 UIA CacheRequest

以 `Name/ControlType/AutomationId/ClassName/IsEnabled/IsOffscreen` 为目标属性，按受控 TreeFilter/TreeScope 批量缓存；动作对象保持完整引用以支持 Invoke/Value。缓存随 UIA 事件或显式 snapshot 刷新，不把旧属性当新状态。

当前安装的 `uiautomation` 模块把 `FindAllBuildCache`、`GetCachedPropertyValue` 等仅列为注释，未提供现成的高层实现；因此需单独评估原生 COM/C# 后端或支持缓存的替代绑定，不能把它当成一行 Python 替换。

### P2：作用域/任务相关裁剪

可以允许调用方指定根节点、交互角色、可见区域和数量限制，在页面内完成确定性裁剪。若需要语义模型筛选，必须把模型成本纳入总延迟；前述文献显示“减少 token”不必然降低端到端时间，且可能损失成功率。

## 4. 建议验收门槛

1. 原 `test_actions.py` 与 `verify.py` 全通过，补 DOM 重排、替换、复制属性、CSS 隐藏、Shadow DOM/iframe 测试。
2. 同一固定夹具重复本原型对比；快照、动作成功率、引用错误率和句柄/内存释放均纳入。
3. 加入 MutationObserver 与 React/Vue 类更新模拟，不因标记产生额外动作、死循环或样式改变。
4. 长驻 daemon 连续 1000 次快照＋动作，验证无持续句柄增长、无过期短 ID 误点。
5. UIA 缓存原型单独在任务自有文档上测量，再考虑引入原生后端。

## 5. 研究限制

本轮没有将原型写回生产代码，没有形成跨网站/真实应用的普适结论，也没有运行文献中的 WorkArena/WebLinx。2026 年 SDO 是明确标注未实验的预印本；观察裁剪论文优化的是完整智能体延迟，不是本项目单次 snapshot。短 ID 高速结果只证明固定夹具中的技术可行性，DOM 副作用仍需实测。

## 6. 生产落地（2026-12-10）

P0 已落地，采用比短 ID 更优的**原生无障碍引用**方案，不再向 DOM 注入属性：

- 观察源：`page.aria_snapshot(mode="ai")`，一次拿整棵无障碍树（含 `[ref=eN]`）；`refs` 只保留可动作 ARIA 角色，最多 40 个。
- 定位：`@eN` 映射到 aria ref，动作用 `page.get_by_ref(ref)` 惰性重解析，不持有 40 个 ElementHandle。Playwright 官方语义保证 ref 只对最新快照有效，天然覆盖"导航后旧引用失效"。
- 同夹具（SHA256 `b61c52bc…`，48 可见按钮 + 1 输入，上限 40）实测 n=15：snapshot 中位数 **12.370 ms**（旧 670.261 ms，约 54 倍）、fill 11.504 ms、click 48.683 ms；点击计数 15/15 回读正确。
- 回归：`test_actions.py`、`test_vision_fallback.py`、`verify.py` 全部通过。

仍未完成（对应第 4 节门槛）：Shadow DOM/iframe 内元素、DOM 重排后旧 ref 的失效语义、长驻 daemon 压力测试、`meta.ref_mode=handle` 兼容回退。这些不改变"默认路径已提速"的结论，但决定了复杂页面下的稳健性边界。
