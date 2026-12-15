@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 냥비서 - 업무 녹화 매크로 AI - 설치 (폐쇄망용)
echo ============================================
echo  냥비서 - 업무 녹화 매크로 AI - 폐쇄망용 설치 (인터넷 필요 없음)
echo ============================================
echo.

if not exist "python\python.exe" goto missing
if not exist "browsers\" goto missing

echo [1/3] 함께 들어 있는 Python과 패키지 확인 중...
"python\python.exe" -c "import flask, playwright, openpyxl, win32com.client, dotenv, anthropic, google.genai, uiautomation" || goto longpath
echo [2/3] 설정 파일 준비 중...
if not exist ".env" copy ".env.example" ".env" >nul
echo [3/3] 시험용 데이터 준비 중...
"python\python.exe" -m mock_system.seed || goto fail
echo.
echo 설치가 끝났습니다. 이제 start.bat 을 더블클릭하세요.
echo.
echo  * 폐쇄망에서는 Gemini·Claude(외부 AI)를 쓸 수 없습니다.
echo    관리 화면 왼쪽 아래 톱니바퀴(AI 연결 설정)에서 "사내 AI" 또는 "내 PC AI (Ollama)"를 고르세요.
echo    AI 없이도 녹화·매크로 실행·엑셀 처리는 동작합니다.
pause
exit /b 0

:missing
echo [오류] python 또는 browsers 폴더가 없습니다.
echo        압축 파일을 "모두 압축 풀기"로 전부 푼 뒤, 푼 폴더 안의 setup.bat 을 실행하세요.
echo        (압축 파일 안에서 바로 실행하면 이 오류가 납니다)
pause
exit /b 1

:longpath
echo.
echo [오류] 압축이 다 풀리지 않은 것 같습니다.
echo        Windows는 파일 경로가 260자를 넘으면 풀지 못합니다. 이 폴더 위치가 너무 깊을 수 있습니다.
echo        지금 위치: %~dp0
echo        C:\AI직원 처럼 짧은 위치에 압축을 다시 푼 뒤 setup.bat 을 실행하세요.
pause
exit /b 1

:fail
echo.
echo [오류] 설치 중 문제가 생겼습니다. 위 메시지를 확인하세요.
pause
exit /b 1
