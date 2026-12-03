#!/bin/bash
# macOS용 설치 (setup.bat과 같은 순서). Finder에서 더블클릭하면 터미널에서 실행된다.
cd "$(dirname "$0")" || exit 1
echo "============================================"
echo " 업무 녹화 매크로 AI - 처음 한 번만 실행하는 설치 (macOS)"
echo "============================================"
echo

fail() { echo; echo "[오류] $1"; read -r -p "엔터를 누르면 창을 닫습니다..."; exit 1; }

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/4] Python 3.11 이상을 찾아 가상환경을 만드는 중..."
  PY=""
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null && "$c" -c "import sys; assert sys.version_info >= (3, 11)" 2>/dev/null; then
      PY="$c"; break
    fi
  done
  [ -n "$PY" ] || fail "Python 3.11 이상을 찾지 못했습니다. https://www.python.org/downloads/ 에서 설치한 뒤 다시 실행하세요."
  "$PY" -m venv .venv || fail "가상환경을 만들지 못했습니다."
fi

echo "[2/4] 필요한 패키지 설치 중... (몇 분 걸릴 수 있습니다)"
.venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt || fail "패키지 설치 실패. 위 메시지를 확인하세요."
echo "[3/4] 자동 실행용 브라우저(Chromium) 설치 중..."
.venv/bin/python -m playwright install chromium || fail "Chromium 설치 실패."
echo "[4/4] 설정 파일과 가상 데이터 준비 중..."
[ -f .env ] || cp .env.example .env
.venv/bin/python -m mock_system.seed || fail "가상 데이터 준비 실패."
echo
echo "설치가 끝났습니다. 이제 start.command 를 더블클릭하세요."
echo "(AI 기능을 쓰려면 .env 파일에 Gemini API 키를 넣으세요. 없어도 규칙 기반으로 동작합니다.)"
echo "(엑셀 녹화·실행은 Windows + Excel 전용이라 macOS에서는 웹 녹화만 쓸 수 있습니다.)"
read -r -p "엔터를 누르면 창을 닫습니다..."
