@echo off
rem ============================================================
rem  we-mp-rss 一键启动脚本
rem  自动检测: Python 环境 -> .venv 虚拟环境 -> 依赖库
rem ============================================================
cd /d %~dp0

set "PYCMD="
call :TRY_PY python
if not defined PYCMD call :TRY_PY py -3.12
if not defined PYCMD call :TRY_PY py -3.13
if not defined PYCMD call :TRY_PY py -3.11
if not defined PYCMD call :TRY_PY py -3.10
if not defined PYCMD call :TRY_PY py -3
if not defined PYCMD goto :NO_PYTHON
echo [INFO] 使用 Python: %PYCMD%

if exist ".venv\Scripts\python.exe" goto :CHECK_DEPS
echo [INFO] 未检测到 .venv，正在创建虚拟环境...
%PYCMD% -m venv .venv
if not exist ".venv\Scripts\python.exe" goto :VENV_FAIL
echo [INFO] 虚拟环境创建成功。

:CHECK_DEPS
".venv\Scripts\python.exe" -c "import fastapi, yaml, sqlalchemy, uvicorn, redis, apscheduler, bs4, jwt, PIL, lxml, httpx" >nul 2>nul
if not errorlevel 1 goto :RUN
echo [INFO] 检测到缺少依赖库，正在自动安装（首次可能需要几分钟）...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :PIP_FAIL
echo [INFO] 依赖安装完成。

:RUN
".venv\Scripts\python.exe" main.py -job True -init True
pause
exit /b

rem ---------- 子过程：测试候选解释器版本是否在 3.10 ~ 3.13 ----------
:TRY_PY
%* -c "import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>nul
if not errorlevel 1 set "PYCMD=%*"
exit /b 0

rem ---------- 错误分支 ----------
:NO_PYTHON
echo.
echo [错误] 未检测到 Python 环境！
echo 请先安装 Python 3.10 ~ 3.13，安装时务必勾选 "Add Python to PATH"。
echo 下载地址:
echo   官方:   https://www.python.org/downloads/
echo   华为镜像: https://mirrors.huaweicloud.com/python/
start "" "https://www.python.org/downloads/"
pause
exit /b 1

:VENV_FAIL
echo.
echo [错误] 创建虚拟环境失败，请检查 Python 安装是否完整后重试。
pause
exit /b 1

:PIP_FAIL
echo.
echo [错误] 依赖库安装失败，请检查网络后重试。
echo 也可手动执行:
echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
pause
exit /b 1