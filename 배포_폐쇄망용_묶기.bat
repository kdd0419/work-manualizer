@echo off
chcp 65001 > nul
cd /d "%~dp0"
echo ============================================
echo  [폐쇄망용] 인터넷이 안 되는 PC에 줄 묶음을 만듭니다
echo ============================================
echo  프로그램 + 휴대용 Python(패키지 포함) + Chromium 을 한 파일로 묶습니다.
echo  처음 한 번은 인터넷에서 받느라 몇 분 걸립니다. (.env, 녹화, 실행 결과는 넣지 않음)
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "tools\make_offline_bundle.ps1"
if errorlevel 1 (
  echo.
  echo 묶기에 실패했습니다. 위 메시지를 확인하세요.
) else (
  echo.
  echo 완료! dist 폴더를 엽니다.
  echo  - teamproject_폐쇄망용_날짜.zip 파일을 폐쇄망 PC로 옮기세요. (보안 반입 절차를 따르세요)
  echo  - 받는 쪽: 압축 풀기 - setup.bat - start.bat  (폐쇄망용_안내.txt 참고)
  start "" "dist"
)
echo.
pause
