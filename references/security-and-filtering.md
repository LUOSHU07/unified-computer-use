# 广告过滤与安全护栏

本机 AdGuard 扩展显示黄色「部分规则未应用」。这份文档说明它到底是什么、能不能消掉，
以及在多 agent 共用同一浏览器的前提下怎么把安全补上。

## 1. 黄色提示的真实含义

AdGuard 5.x 是 Manifest V3 扩展。MV3 用 `declarativeNetRequest` 取代了 `webRequest`：
过滤规则必须在扩展里**预先声明**成静态规则集，浏览器按配额加载，超出或不兼容的部分直接不生效。

所以「部分规则未应用」是 **AdGuard 在 MV3 配额下主动裁剪的结果**，不是配置错误，也不是被攻击。

本机实测：

| 项 | 数值 |
|---|---|
| 扩展版本 | 5.6.2.25（Edge，`pdffkfellgipmhklpdmokmckkkfcopbh`） |
| 声明的静态规则集 | 55 个，文件内规则合计 371 514 条 |
| manifest 中 `enabled=true` 的规则集 | `ruleset_2`，77 923 条 |
| 浏览器实际分配 | `dnr_extension_rules_allocated = 60 665` |
| 已启用规则集 id | `[19, 30, 50]` |

77 923 条规则装进配额后只分配了 60 665 条，差额就是被挡下的部分。此外还有一类规则
**永久无法转换**：复杂正则超出浏览器的正则内存限制（`isRegexSupported` 返回
`memoryLimitExceeded`），这类规则在 MV3 下没有替代写法。AdGuard 官方对外的口径是
98%–99% 的规则可正常应用，剩下的 1%–2% 属于结构性缺口。

结论：**这个黄标无法通过改设置彻底消除**。减少过滤器能让它变小或消失，但代价是拦截覆盖变窄；
真正不受 MV3 约束的只有浏览器之外的那一层。

## 2. 安全基线（本机实测，2026-12-10）

| 项 | 状态 |
|---|---|
| Defender 实时保护 | 开启 |
| Defender 防篡改 | 开启 |
| 病毒库 | 1.465.23.0，当日 02:55 更新 |
| 上次快速扫描 | 2026-12-09 22:49 |
| 系统级 AdGuard | 未安装（无服务、无进程） |

底座是健康的。缺口在于：**MV3 版 AdGuard 已不再内置钓鱼防护**，而 phishing 恰恰是
"agent 被诱导点击"最现实的威胁。

## 3. 三条路径与取舍

| 方案 | 黄标 | 钓鱼防护 | 覆盖 Hermes 等非浏览器应用 | 代价 |
|---|---|---|---|---|
| A. 系统级 DNS 过滤（AdGuard DNS / NextDNS） | 不影响 | 有（已知恶意域） | **有** | DNS 走第三方解析；个别站点可能误拦 |
| B. AdGuard 桌面版 | 不受 MV3 约束 | 有 | 有（WFP 级过滤） | 装一个常驻程序，与扩展功能重叠 |
| C. 精简扩展过滤器 | 可能消失 | 仍无 | 无 | 拦截覆盖变窄 |
| **D. Defender 网络保护（本机采用）** | 不影响 | 有（Microsoft 威胁情报） | **有** | 无；不改变解析路径 |

### 为什么最终选 D 而不是 A

本机实测（2026-12-10）：

| DNS | 解析 `www.baidu.com` 耗时 |
|---|---|
| 本地网关 `<gateway>`（当前在用） | **4.5 ms** |
| AdGuard DNS 94.140.14.14 | 236.7 ms（首次 2 014 ms） |
| AdGuard DNS 94.140.15.15 | 220.1 ms |

换成 AdGuard DNS 会让每次冷解析慢约 50 倍，换来的是"拦截已知恶意域"这一项能力；
而 Defender 网络保护提供同类能力、作用于所有进程（含 Electron 的 Hermes）、
且不改变 DNS 解析路径，因此代价为零。故本机采用 D，DNS 保持 `<gateway>` 未改。

### 实际落地状态

| 项 | 状态 |
|---|---|
| Defender 网络保护 | 已开启（`EnableNetworkProtection = 1`，原为 0） |
| AdGuard「安全 → 网络钓鱼 URL 黑名单」 | 已启用（v2.0.19.1，2026-12-08 更新） |
| AdGuard 启用规则集 | `[19, 30, 42, 50]`，共 4 个 |
| AdGuard 已加载规则 | 101 095 条（启用前 60 665 条，新增 40 430 条） |
| 导航护栏 | 已实现并通过单测 + 端到端 |

黄标文案仍显示「已将活动内置过滤器列表从 4 减少到 4」——两个数字相同，表示**实际没有削减**，
只是 AdGuard 保留了历史上发生过削减的提示标记；重启浏览器后一般会消失。
判定依据是配置层：4 个规则集全部处于 `enabled` 状态且规则全部计入 `dnr_extension_rules_allocated`。

## 4. 已在驱动里加的安全护栏

浏览器内的广告拦截解决不了"agent 被诱导导航到恶意落地页"。这一层由驱动自己做，
在动作下发到浏览器**之前**判定：

- 位置：`scripts/drivers/bsk.py` 的 `unsafe_navigation_reason()`，`_navigate()` 入口调用。
- 只拦**导航目标**，不拦页面内资源（资源过滤仍归 AdGuard），因此不影响正常站点功能。
- 命中时抛 `UnsafeNavigationError`，动作不下发，**不会建立会话、不会写 Intent WAL、无窗口副作用**。
- 默认名单覆盖广告投放/引流域（`googlesyndication.com`、`doubleclick.net`、`taboola.com`、
  `propellerads.com`、`pay4results24.eu`、`adf.ly`、`linkvertise.com` 等）。
- 后缀匹配要求真子域：`notdoubleclick.net` 不会被误伤。

开关：

| 环境变量 | 作用 |
|---|---|
| `UUC_ALLOW_UNSAFE_URL=1` | 关闭护栏（明确需要访问受限域名时） |
| `UUC_BLOCK_HOSTS=a.com,b.test` | 追加自定义拦截域名 |

实测：导航到 `doubleclick.net` 被拒且 `_session_id` 仍为空（零副作用）；随后导航
`example.com` 正常，`refs=1`。

## 5. 多 agent 共用浏览器时的建议

1. 所有 agent 走同一个驱动入口，护栏自动生效；不要各自直接用 CDP。
2. 需要访问被拦域名时，用 `UUC_ALLOW_UNSAFE_URL=1` 临时放开，并在任务结束后关掉。
3. 定期更新 AdGuard 过滤器（MV3 下规则随扩展版本走，更新节奏比 MV2 慢）。
4. 若装了 DNS 过滤，把它当作最后一道线：即使页面里的诱导链接点下去，解析也会失败。

## 6. 排查记录：网页顶部弹出「已超出规则数量限制」

现象：agent 一操作页面就"被拦截"，实际是 AdGuard 在每个网页顶部注入了一个警告 iframe：

```
RootWebArea "Xiaomi MiMo Home"
  Iframe
    paragraph "AdGuard 浏览器扩展已超出规则数量限制。请检查过滤器并禁用不需要的过滤器。"
    @e64 button "规则限制"
    @e65 button "close"
```

这个浮层盖在页面最上层，会挡住点击、污染快照、占用元素编号，agent 误以为操作被拒。

触发条件：**AdGuard 想启用的过滤器数 > 浏览器实际容纳的规则集数**。
本机实测 Edge 容纳 4 个；用户打开「AdGuard 移动广告过滤器」后变成期望 6 个、实际 5 个，于是持续注入。

处置：关掉移动广告过滤器（桌面 Edge 用不到，它针对手机端广告位），期望数与实际数相等后注入消失。

验证方法（两个页面互相印证）：

| 检查 | 命令/手段 | 通过标准 |
|---|---|---|
| 注入是否消失 | bsk snapshot 全文 | 不含「AdGuard」「超出规则」字样 |
| 拦截是否仍有效 | script 标签 `onload`/`onerror` | 广告脚本 `blocked`，正常图片 `loaded` |

**检测陷阱**：用 `fetch(..., {mode:'no-cors'})` 判断拦截会误报——`no-cors` 会把网络层拦截吞成正常响应，实测返回 `ok` 而实际已被拦。必须用 `script`/`img` 的 `onerror` 判定。

**另一个坑**：Edge 窗口标题随活动标签变化（`AdGuard 设置` → `AdGuard 广告拦截程序 Windows 版`），按标题定位窗口的脚本会突然失效。定位窗口一律用 `NativeWindowHandle`。

## 7. 落地方案：AdGuard Home（系统级 DNS 过滤）

MV3 扩展受规则集配额限制，A 方案（换过滤器）治标不治本；付费版 AdGuard for Windows 试用 14 天后需许可证。最终采用 **AdGuard Home**：开源免费，DNS 级过滤，不受配额限制，覆盖所有应用（含 Hermes 这类 Electron 程序）。

### 部署参数（本机实测）

| 项 | 值 |
|---|---|
| 版本 | v1.0.2（2026-12-07 发布） |
| 安装目录 | `D:\AdGuardHome`（解压式部署，注册为 Windows 服务） |
| 服务名 | `AdGuardHome`，Automatic 启动 |
| DNS 监听 | `127.0.0.1:53` |
| Web UI | `http://127.0.0.1:3000` |
| 上游 DNS | `<gateway>`（本机网关，实测 4.5 ms） |
| 系统 DNS | 活动网卡主 `127.0.0.1`、备 `<gateway>` |
| 规则库 | AdGuard DNS filter，**202 849 条** |

**备用 DNS 必须保留**：主 DNS 指向 127.0.0.1 后，若 AdGuard Home 服务意外停止，备用地址能避免全机断网（代价是该段时间失去过滤）。

### 首次配置（无 GUI 自动完成）

服务安装后 53 端口未监听、`/control/status` 会重定向，此时需先完成初始化：

```powershell
# 1. 读网卡与端口
Invoke-RestMethod http://127.0.0.1:3000/control/install/get_addresses

# 2. 提交初始化（返回 "OK\n" 后 53 端口开始监听）
$body = @{
  web = @{ ip = "127.0.0.1"; port = 3000 }
  dns = @{ ip = "127.0.0.1"; port = 53 }
  username = "admin"; password = "<强密码>"
} | ConvertTo-Json -Compress
Invoke-RestMethod http://127.0.0.1:3000/control/install/configure -Method Post `
  -Body $body -ContentType "application/json"
```

后续所有管理接口走 HTTP Basic Auth；`/control/dns_config` 需要提交**完整** dns_info 对象（部分字段提交会把未提供项重置），改上游时先读再改再整体 POST。

### 验收标准

| 检查 | 通过标准 |
|---|---|
| 广告域解析 | `0.0.0.0` |
| 正常站点解析 | 正常 IP |
| HTTP 实测 | 广告请求失败、正常站点 200 |
| 与浏览器无关 | PowerShell 直接请求同样被拦（证明系统级生效） |

### 卸载付费版的坑

`HKLM\SOFTWARE\Adguard` 的 `BundleKey`（`{0d31c87e-...}`）**不是** MSI ProductCode，用它执行 `msiexec /x` 会静默失败、什么都不删。真正的 ProductCode 在 `Uninstall` 注册项里（本机为 `{F7E7F6C0-...}`）。Bundle 安装的产品需要两步：先 `msiexec /x <ProductCode>`，若 `Package Cache` 下仍有 `adGuardSetup.exe` 再执行 `/uninstall /quiet`。卸载前必须先 `Stop-Service` 并结束 `Adguard`/`AdguardSvc` 进程，否则文件被占用。

补充事实：过滤器个数减少不代表防护削弱。本机某次状态为 4 个规则集 / 101 095 条规则，之后变成 2 个规则集 / **119 084 条规则**，规则总数反而更多，拦截实测仍然有效。
