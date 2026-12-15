// 녹화용 이벤트 수집 스크립트. 모든 페이지(이동 후 포함)에 자동 주입된다.
// 수집한 이벤트는 Python 쪽 window.__recordEvent(...)로 보낸다.
(() => {
  // 표시는 window가 아니라 document에 한다: window.open 팝업은 빈 화면(about:blank)의 window를
  // 실제 페이지가 그대로 이어 쓰므로, window에 표시하면 실제 페이지에 감지가 붙지 않았다.
  if (document.__recorderInstalled) return;
  document.__recorderInstalled = true;

  const TEXT_TYPES = new Set(['text', 'password', 'email', 'number', 'date', 'datetime-local',
    'month', 'time', 'search', 'tel', 'url', 'week']);
  const pending = new Set();     // 입력 중이지만 아직 기록하지 않은 입력칸
  let lastSubmitterClick = 0;    // 제출 버튼 클릭 시각 (submit이 클릭으로 일어났는지 구분)

  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim().slice(0, 120);

  // 텍스트 입력칸인지 (키 입력마다 기록하지 않고 변경 완료 시점에 한 번만 기록)
  const isTextField = (el) =>
    (el.tagName === 'INPUT' && TEXT_TYPES.has((el.type || 'text').toLowerCase())) ||
    el.tagName === 'TEXTAREA';

  const maskedValue = (el) => (el.type === 'password' ? '***' : el.value);

  // 연결된 label 텍스트
  function labelOf(el) {
    try { if (el.labels && el.labels.length) return clean(el.labels[0].innerText); } catch (e) {}
    const aria = el.getAttribute && el.getAttribute('aria-label');
    if (aria) return clean(aria);
    const wrap = el.closest && el.closest('label');
    if (wrap) return clean(wrap.innerText);
    return '';
  }

  // 라디오 묶음 같은 그룹 제목 (fieldset > legend)
  function groupLabelOf(el) {
    const fs = el.closest && el.closest('fieldset');
    const lg = fs && fs.querySelector('legend');
    return lg ? clean(lg.innerText) : '';
  }

  // 첫 줄만 (메뉴 상자를 누르면 그 안의 글 전체가 아니라 이름만)
  const firstLine = (s) => clean(String(s || '').split(/\n/).map((x) => x.trim()).find((x) => x) || '');
  // 글자가 없는 그림 버튼·아이콘: 툴팁(title)·그림 설명(alt)
  function hintOf(el) {
    const t = el.getAttribute && (el.getAttribute('title') || el.getAttribute('alt'));
    if (t) return clean(t);
    const img = el.querySelector && el.querySelector('img[alt], [title]');
    return img ? clean(img.getAttribute('alt') || img.getAttribute('title')) : '';
  }

  // 버튼/링크에 보이는 텍스트
  function textOf(el) {
    if (el.tagName === 'INPUT') return ['submit', 'button', 'reset', 'image'].includes(el.type) ? clean(el.value || el.alt) : '';
    if (['BUTTON', 'A'].includes(el.tagName) || el.getAttribute('role') === 'button') return clean(el.innerText) || hintOf(el);
    if (el.tagName === 'FORM') return '';
    const t = firstLine(el.innerText);
    return (t.length <= 40 ? t : '') || hintOf(el);   // 긴 글(상자 전체)은 이름이 아님
  }

  // 누를 수 있게 만든 요소인지 (버튼이 아닌 div·li·td 메뉴도 손가락 모양 커서·onclick이면 누를 수 있음)
  const CLICKABLE = 'button, a, input, select, textarea, label, summary, [role=button], [role=link], [role=menuitem], '
    + '[role=tab], [role=option], [role=treeitem], [role=checkbox], [onclick]';
  function pointerOf(el) {
    for (let cur = el, i = 0; cur && cur.nodeType === 1 && cur !== document.body && i < 6; cur = cur.parentElement, i++) {
      try { if (getComputedStyle(cur).cursor === 'pointer') return cur; } catch (e) { return null; }
    }
    return null;
  }

  // 이 문서가 프레임(iframe) 안이면 그 프레임 이름 (실행할 때 그 안에서 찾음)
  function frameInfo() {
    if (window === window.top) return { frame: '', frame_url: '', top_url: location.href };
    let name = '';
    try { const fe = window.frameElement; name = fe ? (fe.name || fe.id || '') : ''; } catch (e) {}
    let top = '';
    try { top = window.top.location.href; } catch (e) { top = document.referrer || ''; }
    return { frame: name || '(이름 없는 프레임)', frame_url: location.href, top_url: top || location.href };
  }

  // 요소를 다시 찾을 수 있는 CSS 선택자
  function cssPath(el) {
    if (el.id) return '#' + CSS.escape(el.id);
    const tag = el.tagName.toLowerCase();
    if (el.name) {
      let sel = `${tag}[name="${el.name}"]`;
      if (el.type === 'radio' || el.type === 'checkbox') sel += `[value="${el.value}"]`;
      if (document.querySelectorAll(sel).length === 1) return sel;
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body) {
      if (cur.id) { parts.unshift('#' + CSS.escape(cur.id)); break; }
      let part = cur.tagName.toLowerCase();
      const parent = cur.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter((c) => c.tagName === cur.tagName);
        if (same.length > 1) part += `:nth-of-type(${same.indexOf(cur) + 1})`;
      }
      parts.unshift(part);
      cur = parent;
    }
    if (cur === document.body) parts.unshift('body');
    return parts.join(' > ');
  }

  // 링크·버튼 안에 제목(strong 등)이 있으면 그 짧은 글자 (예: 메뉴 카드의 업무 이름)
  function shortTextOf(el) {
    if (!['A', 'BUTTON'].includes(el.tagName)) return '';
    const head = el.querySelector('strong, b, h1, h2, h3, h4');
    return head ? clean(head.innerText) : '';
  }

  function describe(el) {
    const form = el.form || (el.closest && el.closest('form'));
    return {
      short_text: shortTextOf(el),
      tag: el.tagName.toLowerCase(),
      id: el.id || '',
      name: el.getAttribute('name') || '',
      input_type: el.tagName === 'INPUT' ? (el.type || 'text') : '',
      label: labelOf(el),
      group_label: groupLabelOf(el),
      text: textOf(el),
      // 이름표 없는 입력칸의 안내 글자(예: '종목명·지수명 입력') — 단계·변수 이름에 씀
      placeholder: clean((el.getAttribute && (el.getAttribute('placeholder') || el.getAttribute('title'))) || '').slice(0, 30),
      selector: cssPath(el),
      form_method: form ? (form.getAttribute('method') || 'get').toLowerCase() : '',
    };
  }

  // 화면에서 요소 위치 (스크린샷에 빨간 상자를 그리는 용도)
  function rectOf(el) {
    try {
      const r = el.getBoundingClientRect();
      return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) };
    } catch (e) { return null; }
  }

  function send(type, el, extra) {
    try {
      const fi = frameInfo();
      let title = document.title;
      if (fi.frame) { try { title = window.top.document.title || title; } catch (e) {} }
      window.__recordEvent({
        type, ...describe(el), ...(extra || {}), rect: el.tagName === 'FORM' || fi.frame ? null : rectOf(el),
        url: fi.top_url, frame: fi.frame, frame_url: fi.frame_url, title, ts: Date.now(),
      });
    } catch (e) { /* 녹화기 연결이 끊긴 경우 무시 */ }
  }

  // 입력칸마다 마지막으로 기록한 값 — 같은 값을 두 번 기록하지 않게 (칸을 떠날 때 change + Enter 등)
  const sentValue = new WeakMap();
  function sendInput(el) {
    if (sentValue.get(el) === el.value) return;
    sentValue.set(el, el.value);
    send('input', el, { value: maskedValue(el) });
  }

  // change 이벤트 없이 다른 동작으로 넘어간 입력칸을 기록
  function flushPending() {
    for (const el of pending) sendInput(el);
    pending.clear();
  }

  // 누르는 순간(페이지 이동 전) 화면을 미리 찍게 알린다. 클릭 순간에는 이미 이동이 시작될 수 있다.
  const prepare = () => { try { window.__recordPrep && window.__recordPrep(); } catch (e) {} };
  document.addEventListener('pointerdown', prepare, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.keyCode === 13) prepare(); }, true);

  // 입력칸에서 Enter: 검색창처럼 폼 제출 없이 스크립트로 검색하는 사이트가 많아 'enter' 동작으로 기록한다.
  // 한글 입력 중 Enter는 두 번 올 수 있어 0.8초 안의 같은 칸 Enter는 한 번만.
  let lastEnter = 0, lastEnterEl = null;
  document.addEventListener('keydown', (e) => {
    if (!(e.key === 'Enter' || e.keyCode === 13) || !(e.target instanceof Element)) return;
    const el = e.target;
    if (!isTextField(el) || el.tagName === 'TEXTAREA') return;
    const now = Date.now();
    if (el === lastEnterEl && now - lastEnter < 800) return;
    lastEnter = now; lastEnterEl = el;
    pending.delete(el);
    flushPending();
    sendInput(el);   // 이미 같은 값을 기록했으면 다시 기록하지 않음
    send('enter', el, {});
  }, true);

  document.addEventListener('input', (e) => {
    if (isTextField(e.target)) pending.add(e.target);
  }, true);

  document.addEventListener('change', (e) => {
    const el = e.target;
    if (isTextField(el)) {
      pending.delete(el);
      sendInput(el);
    } else if (el.tagName === 'SELECT') {
      const opt = el.selectedOptions && el.selectedOptions[0];
      send('change', el, { value: el.value, option_text: clean(opt ? opt.text : '') });
    }
  }, true);

  document.addEventListener('click', (e) => {
    if (!(e.target instanceof Element)) return;
    // 입력칸 Enter 직후 마우스 위치 없는 클릭 = 브라우저(폼 기본 단추)나 사이트 스크립트가 Enter에 반응해 누른 것.
    // 사람의 동작이 아니고 'enter'로 이미 기록함 (기록하면 실행 때 이미 넘어간 화면에서 그 단추를 찾다가 멈춤)
    if (Date.now() - lastEnter < 1000 && !e.clientX && !e.clientY) return;
    // 누를 수 있는 요소를 찾는다: 버튼·링크·메뉴 → 손가락 커서 요소 → (못 찾으면) 누른 그 요소 = 빈 곳 클릭일 수 있음
    let el = e.target.closest(CLICKABLE);
    let clickable = !!el;
    if (!el) { el = pointerOf(e.target); clickable = !!el; }
    if (!el) el = e.target;
    if (el.tagName === 'SELECT' || el.tagName === 'OPTION') return;   // 드롭다운은 change로 기록
    if (el.tagName === 'LABEL' && el.control) return;                 // 연결된 입력칸 클릭으로 따로 기록됨
    if (isTextField(el)) return;                                      // 입력칸 포커스 클릭은 의미 없음
    // 사이트가 파일을 내려주려고 몰래 만들어 누르는 링크(blob:/data:, 글자 없음)는 사람의 동작이 아님
    if (el.tagName === 'A' && /^(blob|data):/i.test(el.getAttribute('href') || '') && !clean(el.innerText)) return;
    flushPending();
    if ((el.tagName === 'BUTTON' || el.tagName === 'INPUT') && el.type === 'submit') {
      lastSubmitterClick = Date.now();
    }
    const extra = { clickable };
    if (el.tagName === 'INPUT' && (el.type === 'radio' || el.type === 'checkbox')) {
      extra.value = el.value;
      extra.checked = el.checked;
    }
    if (el.tagName === 'A') extra.href = el.getAttribute('href') || '';
    // 요소 안에서 누른 자리: 같은 줄이라도 그림(☐)을 누를 때와 글자를 누를 때 동작이 다른 사이트가 있음
    if (e.isTrusted && (e.clientX || e.clientY)) {
      try {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) extra.click_at = {
          x: Math.round(e.clientX - r.left), y: Math.round(e.clientY - r.top),
          w: Math.round(r.width), h: Math.round(r.height) };
      } catch (err) {}
    }
    send('click', el, extra);
  }, true);

  document.addEventListener('submit', (e) => {
    flushPending();
    if (Date.now() - lastEnter < 1000) return;   // 입력칸 Enter로 일어난 제출 → 'enter' 동작으로 이미 기록함
    const via = Date.now() - lastSubmitterClick < 1000 ? 'click' : 'enter';
    send('submit', e.target, { via });
  }, true);
})();
