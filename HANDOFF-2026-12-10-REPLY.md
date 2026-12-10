# 交接回执：screenshot 异常 + doctor 版本检查

日期：2026-12-10　交接方：Hermes　接收方：玻（修复）　状态：**两项均已处理**

## 一、结论速览

| 项 | 结论 | 证据强度 |
|---|---|---|
| P1 doctor 不查能力 | **已修复**，代码 + 3 个回归测试 + 文档下限 | 单测通过，可复现 |
| P2 screenshot 回退 | **已定位**：扩展侧约 2 秒固定开销，与内容无关；CLI 参数无法绕过 | 对照实验，见下 |
| 附带观察 1 会话残留 | **已修复**：benchmark 显式关闭常驻模式 | 跑前后 `session list` 由 1 变 0 |
| 遗留 3 测量口径 | **已加注**：PERFORMANCE_REPORT.md 顶部说明隔离 profile 不等于日常通道 | 文本改动 |

P2 只定位未消除——成本在 bsk 扩展内部，改它超出本仓库范围。

## 二、P1：doctor 能力检测

改动 `scripts/ucu.py::_cmd_doctor`：

```python
import importlib.metadata as _md
pw_ver = _md.version("playwright")
from playwright.sync_api import Page as _Page
if hasattr(_Page, "get_by_ref"):
    checks.append(("playwright", f"ok {pw_ver}"))
else:
    checks.append(("playwright",
        f"MISSING get_by_ref (playwright {pw_ver}); @eN 动作不可用，"
        f"请 pip install -U 'playwright>=1.65'（实测 1.62.0 无、1.65.1 有）"))
```

同时 `drivers/browser.py::_resolve` 把裸 `AttributeError` 换成带升级指引的 `RuntimeError`。

新增 `scripts/test_doctor.py` 三个用例，用 monkeypatch 替换 `playwright.sync_api.Page`：

1. 无 `get_by_ref` → `rc=1`、`ok=false`、消息含 `MISSING get_by_ref` 与 `playwright>=1.65`
2. 有该 API → `ok <version>`、`rc=0`
3. `_resolve("@e1")` 缺 API → 抛含指引的 `RuntimeError`

关于最低版本：查 playwright 发布记录未找到 `get_by_ref` 的精确引入版本声明。1.65 于 2026-11-05 发布，1.62.0 实测无、1.65.1 实测有，故文档写下限 `>=1.65` 并注明依据是实测；**权威判据仍是 doctor 的能力检测**，不是版本号比较——版本号随时可能因发行商回补而变化。

## 三、P2：screenshot 2 秒固定开销

### 复测确认现象

`benchmark_bsk.py`（修掉会话残留后重跑）：

```
snapshot       n=15  median=  169.9 ms
fill @e1       n=15  median=  276.7 ms
click @e2      n=15  median=  459.5 ms
read @e1       n=15  median=  100.3 ms
observe        n=10  median=  175.0 ms
screenshot     n= 5  median= 2024.6 ms  p95= 2033.1  min=1941.8
window.c = 15   （点击计数正确）
```

交接单的 2003.8 ms 可复现，其余动作同时段正常。

### 排除项（逐条实测）

| 假设 | 实验 | 结果 |
|---|---|---|
| CLI/daemon 通路慢 | `bsk status` 纯查询 | 39.4 ms，排除 |
| 扩展往返慢 | `evaluate 1+1` | 96–113 ms，排除 |
| 窗口不在前台要等合成 | 遮挡 vs 置前各 4 次 | 1982.1 vs 1989.8 ms，差 −7.7 ms，排除 |
| 数据量/编码成本 | 空白页、单行 data: 页、正常页 | 1990 / 2040 / 2001 ms，几乎相同，排除 |
| bsk 特有 vs Chromium 层 | 同页面 Playwright 后端 5 次 | **173.8 ms**，bsk 慢 11.6 倍，锁定在 bsk 扩展侧 |

### 根因位置

`background.js` 中 screenshot 被两层包装：

- `Af(tab, fn, kf)`：`phase:begin` / `phase:end` 的 overlay 显隐包装
- `Nf(e, t, n, r, i)`：真正捕获前先 `vn(e).acquire(t, {format:'png', maxWidth:32, maxHeight:32}, r)` 占用一次预览，`finally` 释放

代码中存在 `Pt=2e3`、`Ey=2e3`、`zv=2e3` 等 2000 ms 常量。2 秒与页面内容完全无关、方差极小，符合固定等待而非编码成本。

### 无法用 CLI 绕过

| 变体 | 耗时 | 返回码 | 说明 |
|---|---:|---|---|
| 默认 viewport | 2001.1 ms | 0 | 成功，1288x827 157 KB |
| `--full-page --timeout 30s` | 73.5 ms | **1** | `this action needs an explicit current observation` |
| `--timeout 5s` 单独 | 36.2 ms | **1** | `--timeout` 是 `--full-page` 的必选依赖 |
| `--quiet` | 1990.7 ms | 0 | 无差别 |

**这里有个必须记下的坑**：第一轮变体测试没检查返回码，看到 `--timeout 5s` 只用 34.6 ms 就当成性能提升写了结论，实际是参数校验失败立即退出。带 `rc` 重测后才纠正。测参数组合时不验返回码，会把快速失败读成优化。

### 建议

需要频繁截图时用 `--driver browser`（Playwright，约 174 ms）或 `--cdp` 直调 CDP；用 bsk 时按 2 秒/张预算。已在 `SKILL.md` 的「局限」补入该特征与依据。

若要根治，需改 bsk 扩展的 overlay/预览逻辑，属第三方二进制与其打包扩展，本仓库无法修改。

## 四、附带观察 1：close() 不结束会话

确认成因：`BskDriver.close()` 在常驻模式（`UUC_BSK_KEEP_SESSION` 默认开启）下直接返回，只清上下文。`benchmark_bsk.py` 用默认值，故残留 `wnkx`。

修复：

- `benchmarks/benchmark_bsk.py` 在创建 driver 后设 `drv._keep_session = False`
- `BskDriver.close()` docstring 写明该行为与调用方责任

验证：跑 benchmark 前后 `bsk session list --json` 由 `["fqbs"]` 变 `[]`。

顺带发现：那次 benchmark 一开始在 `fill @e1` 报「引用失效」，清理残留会话后即恢复正常——**残留会话会干扰后续 benchmark**，正好印证本条的必要性。

## 五、遗留项回应

1. get_by_ref 最低版本：见第二节。未查到官方 changelog 声明，以能力检测为准。
2. screenshot 根因：已定位到扩展侧固定开销，见第三节。
3. 测量口径：已在 `benchmarks/PERFORMANCE_REPORT.md` 第二节末尾加口径提示。
4. `bsk open` 5688 ms：本轮实测 3267 ms（本地 http.server 表单页，daemon 刚重启）。与 daemon 冷热相关，未做受控对比，不改变你「量级不阻塞」的判断。

## 六、改动清单

```
scripts/ucu.py                       doctor 能力检测 + 版本上报
scripts/drivers/browser.py           _resolve 可执行错误
scripts/drivers/bsk.py               close() docstring 说明常驻语义
scripts/test_doctor.py               新增，3 个用例
benchmarks/benchmark_bsk.py          显式关闭常驻模式
benchmarks/PERFORMANCE_REPORT.md     测量口径提示
benchmarks/measure_screenshot.py     新增，可复跑的截图耗时测量
SKILL.md                             依赖版本下限 + screenshot 成本特征
```

回归：`pytest test_bsk.py test_doctor.py` → **22 passed**；`ucu doctor` → `ok true`，`playwright ok 1.65.1`。
