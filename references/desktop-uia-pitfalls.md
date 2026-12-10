# Windows 桌面 UIA 定位陷阱

在真实应用里驱动 UIA 时反复出现的失败模式。全部来自本机实测，不是理论推断。

## 1. 同名控件：工具栏图标 vs 页面元素

**症状**：找到「开关」按钮，点击后状态不变。

**实例**：Edge 扩展页。工具栏上的扩展图标 `ButtonControl` 和页面里的启用开关，`Name` 都包含 `AdGuard 广告拦截器`：

| 控件 | Name | 位置 |
|---|---|---|
| 工具栏图标 | `AdGuard 广告拦截器\n部分规则未应用\n无需访问` | `(1734,55)-(1774,95)` |
| 页面内开关 | `开启 AdGuard 广告拦截器` | `(1430,1725)-(1475,1751)` |

遍历整窗时先命中的是工具栏图标，点它只会弹出扩展 popup，不会切换状态。

**规则**：查找页面内控件时，先定位 `DocumentControl` 子树，只在其内部遍历。

```python
def page_docs(win, min_top=200):
    """取页面 Document，排除工具栏区域。"""
    docs = []
    for c in walk_all(win, max_depth=12):
        if c.ControlTypeName == "DocumentControl":
            r = c.BoundingRectangle
            if r.bottom > r.top and (r.top + r.bottom) // 2 > min_top:
                docs.append(c)
    return docs

# 只在 Document 内找
for d in page_docs(win):
    for c in walk_all(d, max_depth=30):
        if c.ControlTypeName == "ButtonControl" and "目标名" in (c.Name or ""):
            ...
```

补充判据：工具栏图标常带 `无需访问` / `部分规则未应用` 这类状态后缀，页面元素不带。

## 2. 坐标落在视口外

**症状**：`BoundingRectangle` 有非零尺寸，点击却毫无反应。

**实例**：窗口可视区 `(5,100)-(1915,1015)`，目标按钮在 `y=1725`——它在滚动区域里但未滚入视口，点击坐标落到屏幕外。

**规则**：点击前必须校验坐标落在窗口可视区内，否则先滚动。

```python
wr = win.BoundingRectangle
def in_view(r, wr, margin=10):
    return (wr.top + margin < r.top < wr.bottom - margin
            and wr.left < r.left < wr.right)
```

## 3. 滚动：ScrollIntoView 对 Chromium 页面无效

`GetScrollItemPattern().ScrollIntoView()` 在 Edge 扩展页上会返回成功，但元素坐标不变。可靠做法是鼠标滚轮，且**必须先移动光标**——`WheelDown()` 不接受坐标参数，滚的是光标当前位置。

```python
def scroll_until_visible(win, finder, max_rounds=14):
    for _ in range(max_rounds):
        ctrl, rect = finder(win)
        if ctrl is None:
            return None
        if in_view(rect, win.BoundingRectangle):
            return ctrl
        auto.SetCursorPos(960, 560)      # 光标移进页面区域
        time.sleep(0.2)
        auto.WheelDown(3)                # 无 x/y 参数
        time.sleep(0.9)
    return None
```

实测：滚动 2 轮后按钮从 `y=1725` 进入 `y=975`，点击立即生效。

## 4. SendKeys 键名

`uiautomation.SendKeys` 对未知键名不是忽略而是抛 `TypeError: ord() expected a character`。`{PgDn}` 就是非法写法——它被当成 4 个字符逐个解析。翻页优先用滚轮；确实要按键时先确认键名表，不要凭 VK 别名猜。

## 5. 窗口定位

**不要用窗口标题定位窗口**。Chromium 系浏览器的标题随活动标签变化，脚本会在运行中途突然找不到目标：

- `AdGuard 设置 和另外 1 个页面` → 用户切标签后变成 `AdGuard 广告拦截程序 Windows 版 和另外 3 个页面`

用 `NativeWindowHandle` 锁定。若 hwnd 事先未知，拿到 hwnd 后全程复用。

### 5.1 类名不能区分 Electron 应用

**症状**：脚本本该操作浏览器，却把别的应用窗口拉到前台。

**实例**：按 `ClassName` 含 `Chrome_WidgetWin` 筛选 Edge 窗口，结果把 Obsidian 也选进来——Obsidian 是 Electron 应用，窗口类名同样是 `Chrome_WidgetWin_1`。随后按「子控件数量最多」挑主窗口，知识库控件多，Obsidian 被选中，`SetActive()` 直接把它切到前台。

本机上类名为 `Chrome_WidgetWin_*` 的进程不止浏览器：Edge、Hermes（Electron）、Obsidian（Electron），以及 `msedgewebview2` 这类被别的程序内嵌的 WebView 宿主。

**规则**：用**进程名**过滤，不用类名。

```python
import psutil, uiautomation as auto

def windows_of_process(exe_name: str) -> list:
    """只返回指定可执行文件的顶层窗口。exe_name 如 'msedge.exe'。"""
    out = []
    for w in auto.GetRootControl().GetChildren():
        if w.ControlTypeName != "WindowControl":
            continue
        try:
            name = psutil.Process(w.ProcessId).name().lower()
        except Exception:
            continue          # 进程已退出，跳过
        if name == exe_name.lower():
            out.append(w)
    return out
```

挑选主窗口时，在同进程的窗口里按「标题含稳定子串」或「面积最大」选，**不要**用子控件数量——控件多的往往是内容复杂的编辑器，不是你要的浏览器。

## 6. 状态验证不要只看 UI 文本

UI 文本可能是缓存的。判断扩展是否真的禁用，读配置文件比读界面可靠：

```powershell
# Edge: extensions.settings.<id>.disable_reasons  1 = 用户禁用
$p = "$env:LOCALAPPDATA\Microsoft\Edge\User Data\Default\Secure Preferences"
(Get-Content $p -Raw | ConvertFrom-Json).extensions.settings.<ext_id>.disable_reasons
```

同理，AdGuard 过滤器是否真的生效，用 DNS 查询验证，不要读它自己的设置页文案——那页面会长期显示「已达上限」之类的陈旧标记。

## 7. 排查顺序建议

按代价从低到高：

1. 读配置文件/数据库确认目标状态（秒级，无副作用）
2. 用命令行/API 改变状态（如 `msiexec`、HTTP 接口）
3. UI 自动化点击（最脆弱，只在前面都不可行时用）

本轮真实验证了这个顺序：AdGuard 的过滤器配置、扩展启用状态、DNS 生效与否，最终都靠读文件/查 DNS 确认，UI 只能用来触发动作，不能用来判断结果。
