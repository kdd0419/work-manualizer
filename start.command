#!/bin/bash
# macOS용 실행 (start.bat과 같음). Finder에서 더블클릭하면 터미널에서 실행된다.
cd "$(dirname "$0")" || exit 1
if [ ! -x ".venv/bin/python" ]; then
  echo "처음 실행이라면 setup.command 를 먼저 더블클릭해 설치하세요."
  read -r -p "엔터를 누르면 창을 닫습니다..."
  exit 1
fi
echo "============================================"
echo " 업무 녹화 매크로 AI"
echo "============================================"
echo " 잠시 후 브라우저에 관리 화면이 열립니다: http://localhost:8000"
echo " 이 터미널 창을 닫으면(또는 Ctrl+C) 프로그램이 종료됩니다."
# macOS의 AirPlay 수신 모드가 가상 시스템과 같은 5000번 포트를 쓰면 미리 알려 준다
if curl -s -m 2 -o /dev/null -D - http://localhost:5000/ 2>/dev/null | grep -qi "AirTunes"; then
  echo " [주의] AirPlay 수신 모드가 5000번 포트를 쓰고 있어 가상 업무 시스템이 켜지지 않습니다."
  echo "        시스템 설정 → 일반 → AirDrop 및 Handoff → AirPlay 수신 모드를 끄고 다시 실행하세요."
  echo
fi
echo
.venv/bin/python -m app.server
