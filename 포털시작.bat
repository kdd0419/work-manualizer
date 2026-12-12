@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 부서 매뉴얼 포털
rem 개인 업무 도우미와 같은 Python을 쓴다 (일반용: .venv / 폐쇄망용: python\)
set "PY=.venv\Scripts\python.exe"
if exist "python\python.exe" set "PY=python\python.exe"
if not exist "%PY%" (
  echo 처음 실행이라면 setup.bat 을 먼저 더블클릭해 설치하세요.
  pause
  exit /b 1
)
echo ============================================
echo  부서 매뉴얼 포털 (부서 공유용, 로그인 필요)
echo ============================================
echo  브라우저에서 아래 주소로 접속하세요. 처음이면 전체 관리자 계정을 만드는 화면이 나옵니다.
echo  다른 PC에서도 접속하게 하려면 .env 에 PORTAL_HOST=0.0.0.0 을 넣고 다시 실행하세요.
echo  이 검은 창을 닫으면 포털이 종료됩니다.
echo.
"%PY%" -m portal.server
pause
