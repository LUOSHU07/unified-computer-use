# Token 消耗记录

计量口径：`tiktoken` `cl100k_base`。图像 token 为估算（512×512 分块 × 170），不是实测计费值。
数据来源：`benchmarks/results/stress-tokens.json`（`python benchmarks/bench_stress.py --stage tokens`）。

## 1. 快照体积（决定每步主要成本）

| 页面 | 驱动 | refs | VOM tokens | VOM 字符 | 完整返回包 tokens | 每 ref tokens |
|---|---|---:|---:|---:|---:|---:|
| small | bsk | 49 | 526 | 1 436 | 2 272 | 10.7 |
| real | bsk | 75 | 2 159 | 6 180 | 4 935 | 28.8 |
| small | playwright | 40 | 317 | 857 | 1 686 | 7.9 |
| real | playwright | 40 | 322 | 760 | 1 683 | 8.1 |

要点：bsk 的 VOM 随页面规模线性增长（49→75 refs 时 526→2 159 tokens，每 ref 从 10.7 升到 28.8），
因为真实站点每个节点的可访问名更长。Playwright 侧有 40 ref 上限，所以体积被压平。

## 2. 截断与增量

| 指标 | small/bsk | real/bsk |
|---|---:|---:|
| `--max-tokens 300` 后 tokens | 256 | 273 |
| 截断后保留 refs | 22 | 10 |
| `truncated` | true | true |
| `step` 原始返回 | 1 013 | 2 816 |
| `step` 经驱动裁剪 | 526 | 685 |
| 页面未变化时的返回包 | 23 | 23 |

截断把 refer 数压到 10~22 个，大页面会丢失大量可操作目标，属于"省 token 换能力"的取舍；
驱动裁剪（只回 VOM 正文）在 real 页面上省 76%（2 816 → 685）。

## 3. 动作载荷（模型发出的部分，很小）

| 动作 | tokens |
|---|---:|
| click | 11 |
| fill | 15 |
| snapshot | 5 |

单步成本几乎全在**返回**，不在动作本身。

## 4. 十步任务的两种读法

| 组合 | 每步全量重读 | 首次全量 + 9 次未变化 | 节省 |
|---|---:|---:|---:|
| small/bsk | 22 720 | 2 479 | 89.1% |
| real/bsk | 49 350 | 5 142 | 89.6% |
| small/playwright | 16 860 | 2 154 | 87.2% |
| real/playwright | 16 830 | 2 151 | 87.2% |

前提是页面在 9 步里没有变化；一旦有变化就得重新观察，节省比例会下降。

## 5. 本轮借用/窗口验证的实测

| 动作 | 字符 | tokens（驱动侧） | refs |
|---|---:|---:|---:|
| navigate | 923 | 195 | 1 |
| snapshot | 923 | 236 | 2 |
| evaluate | 68 | 39 | 0 |
| 借用 mimo 页面的 snapshot | 6 180 | 2 159 | 75 |

借用后在你的真实页面上观察一次，成本与 real/bsk 一致（约 2.2 k tokens）；
如果只是读一个字段（如余额），用 `read` 或 `evaluate`（几十 tokens）比整页快照便宜两个数量级。

## 6. 使用建议

1. 大页面先用 `--max-tokens` 截断，或直接对目标用 `read`/`evaluate` 取字段，不要整页快照。
2. 同一页面连续动作时复用已观察的 ref，避免每步重读（这是 87%~90% 节省的来源）。
3. 需要全量目标时再放开截断，并把结果缓存在会话侧，不要每轮重取。
