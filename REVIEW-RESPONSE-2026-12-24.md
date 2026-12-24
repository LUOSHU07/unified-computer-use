# 复评意见修改说明（2026-12-24）

对应评测报告：`#0026 unified-computer-use｜开发者测评反馈报告`（v2.0 复核版，2026-12-18）。
本次修改针对报告「六、给作者的反馈与建议」4 条与「复评修改要求与验证标准」1–3 条，
另补齐此前已修未记的跨平台改动说明。

## 一、修改清单

| # | 报告问题 | 修改内容 | 位置 |
|---|---|---|---|
| 1 | macOS/Linux 拉不起浏览器；只设 TMP/TEMP，未设 `MAC_CHROMIUM_TMPDIR` | `_apply_temp_env()` 启动前把 `TMP`、`TEMP`、`TMPDIR`、`MAC_CHROMIUM_TMPDIR` 一并指向 `workdir/tmp`；`find_browser()` 支持 Windows 常见路径/注册表、macOS `/Applications`、Linux `shutil.which`；系统无浏览器时回退 Playwright 自带 Chromium；`ucu doctor` 对两者都认 | `scripts/drivers/browser.py`、`scripts/ucu.py` |
| 2 | 桌面驱动顶层 `import uiautomation` 拖垮自检与浏览器通道 | `desktop.py` 改为调用点 `_auto()` 延迟导入，非 Windows 调用时给出明确平台错误；`ucu doctor` 在非 Windows 将 `uiautomation` 标为 `skipped (non-Windows: ...)` 而非 MISSING；`UnifiedRuntime.__init__` 实例化 `DesktopDriver` 不再触碰 UIA | `scripts/drivers/desktop.py`、`scripts/ucu.py`、`scripts/runtime.py` |
| 3 | 仓库混入无关二进制（搜狗输入法目录）、根目录缺 LICENSE、SKILL 描述纯英文且触发范围过宽 | 无关目录已在前次提交移除；新增 MIT `LICENSE`；修复 `.gitignore` 注释乱码并删除误生成的 `%SystemDrive%/` 规则；SKILL.md frontmatter `description` 改为中英双语并收窄到明确的界面交互场景 | `LICENSE`、`.gitignore`、`SKILL.md` |
| 4 | `borrow_confirm` 靠调用方自觉，经调试端口接管已有浏览器时不拦截 | 运行时强制门：`--cdp` 建立连接前自动发 `borrow_confirm`（`target=cdp:<url>`），未获人工 `approve` 不连接，拒绝/超时 fail-closed 抛 `PermissionError`；未授权时运行时拒绝任何派往 CDP 浏览器的动作；daemon 的 CDP 快通道改为显式 `UUC_FAST_SHOT=1` 才预热且要求控制权在 agent 侧；删除自动点击「允许远程调试」授权框的代码（与 v2.1.0 一致） | `scripts/runtime.py`、`scripts/daemon.py`、`scripts/drivers/fast_shot.py` |
| 5 | 文档未明确禁止请求放开沙箱全部权限 | SKILL.md 安全规则新增「不请求放开沙箱全盘权限」；补充 CDP 强制门、快通道默认关闭与授权框由人工点击的说明 | `SKILL.md`、`README.md` |
| 6 | （附带）CLI 读取 Windows 编辑器写出的带 BOM JSON 失败 | `_load_action` 读取动作文件改用 `utf-8-sig` | `scripts/ucu.py` |

## 二、验证记录

本机为 Windows 11 / Python 3.12.14 / Playwright 1.65.1，以下为实测结果：

- 单元测试：`python -m pytest -q` → **80 passed**（含新增 `scripts/test_feedback_1224.py` 与 `scripts/test_doctor.py` 两个非 Windows 用例）。
- 自检：`python scripts/ucu.py doctor` → `{"ok": true, ...}`，退出码 0；`uiautomation` 显示 `ok`，`browser` 显示本机 Edge 路径。
- 非 Windows 分支（单测模拟）：`sys.platform="darwin"` 下 doctor 输出 `uiautomation=skipped (non-Windows: darwin)` 且 `rc=0`；系统浏览器缺失但存在 Playwright 自带 Chromium 时 doctor 通过。
- 浏览器通道冒烟：`ucu run` 用系统 Edge 无头导航 `https://example.com` → `{"ok": true, ... "text": "Example Domain"}`。
- CDP 运行门实测（`ucu run --cdp http://127.0.0.1:9222`）：
  - 人工 `deny` → 退出码 1，`PermissionError: borrow_confirm 未通过...`，未发起连接；
  - 人工 `approve` → 进入 `connect_over_cdp`，因 9222 无浏览器报 `ECONNREFUSED`。

## 三、未在本机覆盖的部分

- 本机无 macOS/Linux 宿主，跨平台路径与沙箱临时目录行为由单元测试（模拟 `sys.platform`、注入临时目录、回退分支）覆盖，未做真机运行。
- 原测 `eln_portal` 色谱动态工作台属于评测方输入材料，不在本仓库内，无法在本机复跑 4 项交付物验收；本次只验证了浏览器通道可正常拉起与导航（见上）。

## 四、后续补充（借鉴 Skydive 交互语义）

在复评整改之外，参照 OpenAI Skydive 及其开源复现项目的交互机制补充了运行时语义（细节见 `README.md`「Runtime safety gates」与 `references/action-protocol.md`）：

- `click` 目标名命中高风险词时先走 `request_help` 人工门，未批准不点击（`UUC_DANGER_GATE=0` 可关）；CSS 选择器目标会先解析元素文本再判定；
- `snapshot` 的 `meta.version` 可带入 `click`/`fill`/`read`/`press`，页面变化或版本过期抛 `StaleSnapshotError`；
- `click`/`fill`/`press` 返回 `meta.changed`；`read` 对密码框只回 `••••••`；
- `ucu stop` 立即中断人工门等待并拒绝后续动作，`ucu handoff --to agent` 恢复；`ucu run --dry-run` 只校验回显不派发；
- 修复桌面启动 cwd 导致的 `%SystemDrive%/ProgramData/SogouInput` 仓库污染（启动时 `cwd` 改为临时目录，`.gitignore` 保留该目录）。

