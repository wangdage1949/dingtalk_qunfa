@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 优先用带 tkinter 的 Python 启动（pythonw 不弹黑窗口）
if exist "C:\Python314\pythonw.exe" (
    start "" "C:\Python314\pythonw.exe" "%~dp0dingtalk_panel.py"
    exit /b
)
if exist "C:\Python314\python.exe" (
    "C:\Python314\python.exe" "%~dp0dingtalk_panel.py"
    pause
    exit /b
)

rem 兜底：用系统 PATH 里的 python
python "%~dp0dingtalk_panel.py"
if errorlevel 1 (
    echo.
    echo 启动失败：没找到可用的 Python，或该 Python 不带 tkinter。
    echo 请安装官方 Python（勾选 tcl/tk）后重试。
    pause
)
