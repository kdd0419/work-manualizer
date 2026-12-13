# 발표 자료 (GitHub Pages)

냥비서 소개 발표. HTML·CSS·JS만으로 된 정적 페이지입니다.

```
ppt/
  index.html        슬라이드 13장 (내용은 여기서 고침)
  css/style.css     디자인 (색·글꼴은 맨 위 :root 변수)
  js/deck.js        넘기기, 영상 재생, 편집 모드
  static/
    intro.mp4       01 Intro 영상    ← 넣을 파일
    demo.mp4        12 시연 영상     ← 넣을 파일
    outro.mp4       13 Outro 영상    ← 넣을 파일
    img/            마스코트, screenshot/ 시연 화면 캡처
```

영상 파일이 없으면 그 자리에 "영상을 넣으면 여기서 재생됩니다" 안내가 보입니다.
파일 이름을 위와 똑같이 맞춰 넣으면 됩니다 (MP4, H.264 권장, 한 파일 100MB 미만 — GitHub 제한).

## 보기

- 내 PC: `ppt` 폴더에서 `python -m http.server 8080` → http://localhost:8080
- 배포: `main`에 `ppt/` 변경을 push하면 `.github/workflows/pages.yml`이 배포합니다.
  처음 한 번 저장소 **Settings → Pages → Source → GitHub Actions** 로 바꿔 주세요.
  주소: https://kdd0419.github.io/work-manualizer/

## 조작

| 키 | 동작 |
|---|---|
| 화면 좌우 끝 ← → 버튼 | 이전 / 다음 |
| → ↓ Space Enter PageDown | 다음 |
| ← ↑ Backspace PageUp | 이전 |
| Home / End | 처음 / 끝 |
| P 또는 영상 클릭 | 영상 재생·멈춤 |
| F | 전체 화면 |
| E 또는 왼쪽 위 모서리 | 편집 모드 (글자 고치기) |
| Ctrl+S | 고친 내용을 index.html로 내려받기 → `ppt/index.html`에 덮어쓰기 |

주소 끝에 `#5` 처럼 쪽 번호를 붙이면 그 쪽부터 열립니다.
브라우저가 소리 있는 자동재생을 막으면 영상 가운데 ▶ 버튼이 나옵니다. 한 번 누르면 됩니다.
