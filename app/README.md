# app/ — 관리 화면

Flask 서버(`server.py`)와 정적 화면(`static/index.html`, `static/app.js`, `static/style.css`)으로 만든 관리 화면입니다.
프런트 프레임워크는 쓰지 않았습니다(배경: [docs/decisions/003](../docs/decisions/003-HTML-관리화면.md)).

실행: `python -m app.server` 또는 루트의 `start.bat` → http://localhost:8000

- 탭: ① 녹화 → ② 해석 → ③ 매뉴얼 → ④ 매크로 실행 (+ ④ 🔗 업무 연결)
- 왼쪽 메뉴: 🧭 사용 안내, 📁 내 매뉴얼 정리, 🏢 부서 매뉴얼 포털 ↗, 👥 AI 직원 현황판
- 녹화·해석·실행처럼 오래 걸리는 작업은 별도 프로세스로 띄우고, 진행 로그를 0.7초마다 받아 화면에 보여 줍니다
  (브라우저 자동화가 서버 스레드와 섞이지 않게).
- 탭별 상세와 API는 [docs/개발자-가이드.md](../docs/개발자-가이드.md)의 "관리 화면" 절에 있습니다.
