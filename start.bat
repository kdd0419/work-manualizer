@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 냥비서 - 업무 녹화 매크로 AI
rem 일반용: setup.bat이 만든 .venv / 폐쇄망용: 묶음에 들어 있는 python\, browsers\
set "PY=.venv\Scripts\python.exe"
if exist "python\python.exe" set "PY=python\python.exe"
if exist "browsers\" set "PLAYWRIGHT_BROWSERS_PATH=%~dp0browsers"
if not exist "%PY%" (
  echo 처음 실행이라면 setup.bat 을 먼저 더블클릭해 설치하세요.
  pause
  exit /b 1
)
echo ============================================
echo  냥비서 - 업무 녹화 매크로 AI
echo ============================================
echo  잠시 후 브라우저에 관리 화면이 열립니다: http://localhost:8000
echo  이 검은 창을 닫으면 프로그램이 종료됩니다.
echo.
"%PY%" -m app.server
pause
