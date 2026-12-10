@echo off
chcp 65001 >nul 2>&1
setlocal EnableExtensions EnableDelayedExpansion
pushd "%~dp0" || (echo [PetitPad] cannot enter script folder & pause & exit /b 1)

rem 用法：
rem   双击            -> 优先运行 dist\PetitPad_new.exe，其次 dist\PetitPad.exe（无需 Python，最通用）
rem   --source        -> 强制走源码模式（开发调试）
rem 找不到 exe 时依次尝试 项目自带 .venv\python.exe -> 系统 python -> py -3
if /i "%~1"=="--source" goto :source

rem 优先启动新版 exe（旧版被占用时也能用）；两者都不存在才走源码模式。
if exist "%~dp0dist\PetitPad_new.exe" (
  start "" "%~dp0dist\PetitPad_new.exe"
  goto :done
)
if exist "%~dp0dist\PetitPad.exe" (
  start "" "%~dp0dist\PetitPad.exe"
  goto :done
)

:source
set "PYEXE="
if exist "%~dp0.venv\Scripts\python.exe" set "PYEXE=%~dp0.venv\Scripts\python.exe"
if not defined PYEXE (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PYEXE (
      echo %%P | find /i "WindowsApps" >nul
      if errorlevel 1 set "PYEXE=%%P"
    )
  )
)

if defined PYEXE (
  "%PYEXE%" "%~dp0petitpad_entry.py" --open --admin
  goto :check
)

where py >nul 2>&1
if not errorlevel 1 (
  py -3 "%~dp0petitpad_entry.py" --open --admin
  goto :check
)

echo.
echo  [PetitPad] 未找到可用的 Python，且 dist\PetitPad.exe 不存在。
echo  请直接使用随包附带的 dist\PetitPad.exe，或安装 Python 3.10+ 后重试。
echo.
pause
exit /b 9009

:check
if errorlevel 1 (
  echo.
  echo  [PetitPad] 启动失败，错误码 !errorlevel!。请查看上方 Python 报错信息。
  echo  若提示 9009，说明 Python 命令不存在，请改用 dist\PetitPad.exe。
  pause
  popd
  endlocal
  exit /b 1
)

:done
popd
endlocal
