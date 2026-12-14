@echo off
rem 双击启动人机协作控制面板（无控制台窗口，窗口置顶）
start "" "<user-home>\AppData\Local\Programs\Python\Python313\pythonw.exe" "%~dp0control_panel.py" --ontop
