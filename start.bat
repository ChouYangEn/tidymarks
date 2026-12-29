@echo off
rem Bookmark Tagger - run from source (Windows). Double-click: creates .venv on first use, then starts the
rem server and opens the browser. This window is the server log; close it or press Ctrl+C to stop.
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title Bookmark Tagger
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

if exist ".venv\Scripts\python.exe" goto :run

echo 第一次使用：建立 Python 環境（.venv）並安裝套件，約需 1-3 分鐘…
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto :nopython
%PY% -m venv .venv || goto :nopython
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :pipfail

:run
".venv\Scripts\python.exe" starter.pyw --console %*
if errorlevel 1 (
  echo.
  echo 伺服器異常結束（見上方訊息）。
  pause
)
exit /b

:nopython
echo 找不到 Python 3.10 以上。請到 https://www.python.org/downloads/ 安裝（勾選 Add python.exe to PATH），
echo 或改用 Releases 頁面的 Windows 安裝檔（不需要 Python）。
pause
exit /b 1

:pipfail
echo 安裝套件失敗（見上方訊息）。修正後刪掉 .venv 資料夾再雙擊一次 start.bat。
pause
exit /b 1
