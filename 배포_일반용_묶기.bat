@echo off
chcp 65001 > nul
cd /d "%~dp0"
echo ============================================
echo  [일반용] 인터넷이 되는 PC·GitHub용 묶음을 만듭니다
echo ============================================
echo  프로그램 파일만 묶습니다. 받는 쪽에서 setup.bat 이 인터넷으로 Python 패키지를 설치합니다.
echo  (.env, 녹화, 실행 결과, .venv 제외)
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "tools\make_github_zip.ps1"
if errorlevel 1 (
  echo.
  echo 묶기에 실패했습니다. 위 메시지를 확인하세요.
) else (
  echo.
  echo 완료! dist 폴더를 엽니다.
  echo  - teamproject_github 폴더 안의 파일을 GitHub 저장소 "Add file - Upload files" 화면에 끌어다 놓으세요.
  echo  - teamproject_일반용_날짜.zip 파일은 Google Drive, 카카오톡 등으로 팀원에게 보낼 때 사용하세요.
  start "" "dist"
)
echo.
pause
