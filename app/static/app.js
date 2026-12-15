// 관리 화면 동작: 서버 API(/api/...)를 불러 화면을 그린다.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const state = { hasKey: false, aiInit: false, recId: null, macro: null, recordings: [], tab: 'record', excel: true, xlFiles: [] };
const MOCK_PREFIX = 'http://localhost:5000';

// ================================================================ 공통 도우미

// 서버 API 호출 (오류면 메시지와 함께 예외)
async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: { 'Content-Type': 'application/json' } };
  if (opts.body) { init.method = opts.method || 'POST'; init.body = JSON.stringify(opts.body); }
  const res = await fetch(path, init);
  checkUiVersion(res.headers.get('X-UI-Version'));
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `${res.status} ${res.statusText}`);
  return data;
}

// 프로그램 화면이 고쳐졌는데 예전 화면을 쓰고 있으면 위쪽에 새로고침 안내 (작업 중일 수 있어 자동으로 새로고침하지 않음)
function checkUiVersion(v) {
  if (!v) return;
  if (!state.uiVersion) {   // 이 화면이 받은 버전 (app.js 주소의 ?v=), 없으면 처음 받은 응답 기준
    const m = (($('script[src*="app.js"]') || {}).src || '').match(/[?&]v=(\d+)/);
    state.uiVersion = m ? m[1] : v;
  }
  if (v === state.uiVersion || $('#ui-stale')) return;
  const bar = document.createElement('div');
  bar.id = 'ui-stale';
  bar.innerHTML = '🔄 프로그램 화면이 새로 바뀌었습니다. <button class="sm primary">새로고침</button> <small>(하던 작업 창은 닫힙니다)</small>';
  bar.querySelector('button').onclick = () => location.reload();
  document.body.prepend(bar);
}

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const tag = (text, cls = '') => `<span class="tag ${cls}">${esc(text)}</span>`;
const useAI = () => $('#use-ai').checked;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 표 행이 차례로 나타나는 효과
function animateRows(tbody) {
  $$('tr', tbody).forEach((tr, i) => { tr.classList.add('in'); tr.style.animationDelay = `${Math.min(i, 15) * 28}ms`; });
}

// 오른쪽 아래 알림. action({label, onClick})을 주면 버튼이 붙고 조금 더 오래 보인다
function toast(msg, kind = 'info', action = null) {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.innerHTML = `<span class="ti">${kind === 'ok' ? '✓' : kind === 'bad' ? '!' : 'i'}</span><span>${esc(msg)}</span>`;
  if (action) {
    const b = document.createElement('button');
    b.className = 'toast-act';
    b.textContent = action.label;
    b.onclick = () => { action.onClick(); el.remove(); };
    el.appendChild(b);
  }
  $('#toasts').appendChild(el);
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 400); }, action ? 7000 : 3800);
}

// 버튼 누를 때 물결 효과
document.addEventListener('click', (e) => {
  const b = e.target.closest('button, a.button');
  if (!b || b.disabled) return;
  const r = b.getBoundingClientRect(), size = Math.max(r.width, r.height);
  const s = document.createElement('span');
  s.className = 'ripple';
  Object.assign(s.style, { width: `${size}px`, height: `${size}px`, left: `${e.clientX - r.left - size / 2}px`, top: `${e.clientY - r.top - size / 2}px` });
  b.appendChild(s);
  setTimeout(() => s.remove(), 650);
});


// 성공 축하 폭죽 (외부 라이브러리 없이 canvas로)
function confetti() {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const cv = $('#confetti'), ctx = cv.getContext('2d');
  cv.width = innerWidth; cv.height = innerHeight;
  const colors = ['#4f46e5', '#7c3aed', '#06b6d4', '#22c55e', '#f59e0b', '#ec4899'];
  const parts = Array.from({ length: 140 }, () => ({
    x: innerWidth / 2 + (Math.random() - .5) * 200, y: innerHeight * .35,
    vx: (Math.random() - .5) * 14, vy: -Math.random() * 13 - 4, r: Math.random() * 6 + 4,
    c: colors[Math.floor(Math.random() * colors.length)], rot: Math.random() * 6, vr: (Math.random() - .5) * .3,
  }));
  let frame = 0;
  (function draw() {
    ctx.clearRect(0, 0, cv.width, cv.height);
    parts.forEach((p) => {
      p.vy += .35; p.vx *= .99; p.x += p.vx; p.y += p.vy; p.rot += p.vr;
      ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.rot); ctx.fillStyle = p.c;
      ctx.globalAlpha = Math.max(0, 1 - frame / 140); ctx.fillRect(-p.r / 2, -p.r / 2, p.r, p.r * .6); ctx.restore();
    });
    if (++frame < 140) requestAnimationFrame(draw); else ctx.clearRect(0, 0, cv.width, cv.height);
  })();
}

// 오래 걸리는 작업 실행: 로그를 실시간으로 보여 주고, 끝나면 작업 정보를 돌려준다
async function runJob(body, prefix, buttons = [], label = '작업', onStart = null, onPoll = null, attachId = null) {
  const box = $(`#${prefix}-job`), badge = $(`#${prefix}-badge`), msg = $(`#${prefix}-msg`), log = $(`#${prefix}-log`);
  box.hidden = false; box.classList.remove('finished'); log.textContent = ''; msg.textContent = '';
  badge.className = 'badge running'; badge.textContent = '진행 중';
  const main = buttons[0];
  buttons.forEach((b) => (b.disabled = true));
  if (main) { main.disabled = false; main.classList.add('loading'); }
  try {
    const { id } = attachId ? { id: attachId } : await api('/api/jobs', { body });   // attachId: 이미 돌고 있는 작업을 다시 지켜봄
    if (onStart) onStart(id);
    while (true) {
      await sleep(700);
      const job = await api(`/api/jobs/${id}`);
      log.textContent = job.log.join('\n');
      log.scrollTop = log.scrollHeight;
      if (onPoll) onPoll(job, id);
      if (job.status !== 'running') {
        badge.className = `badge ${job.status}`;
        badge.textContent = job.status === 'done' ? '완료' : '실패';
        toast(job.status === 'done' ? `${label} 완료` : `${label} 실패 — 로그를 확인하세요`, job.status === 'done' ? 'ok' : 'bad');
        return job;
      }
    }
  } catch (e) {
    badge.className = 'badge failed'; badge.textContent = '오류'; msg.textContent = e.message;
    toast(e.message, 'bad');
    return { status: 'failed', log: [], error: e.message };
  } finally {
    box.classList.add('finished');
    buttons.forEach((b) => { b.disabled = false; b.classList.remove('loading'); });
  }
}

// ================================================================ 사이드바 상태

async function refreshStatus() {
  try {
    const s = await api('/api/status');
    const ai = $('#use-ai');
    if (!state.aiInit || state.hasKey !== s.has_key) {
      ai.disabled = !s.has_key;
      ai.checked = s.has_key;
      state.hasKey = s.has_key; state.aiInit = true;
    }
    $('#ai-chip').classList.toggle('disabled', !s.has_key);
    $('#ai-chip').title = s.has_key ? `${s.provider} · 모델: ${s.model || '서버 기본'}${s.external ? ' (외부 서비스 — 내부 정보는 사내 AI로)' : ''}`
      : '.env에 AI 설정이 없어 규칙 기반으로만 동작합니다';
    const pname = { gemini: 'Gemini', claude: 'Claude', openai: '사내 AI', ollama: '내 PC AI' }[s.provider_id] || 'AI';
    $('#ai-text').textContent = s.has_key ? `${pname} · ${s.model || '기본 모델'}` : 'AI 키 없음 · 규칙 기반';
    $('#ai-chip').dataset.tip = $('#ai-text').textContent;
    state.aiExternal = s.external;
    checkUrl(); checkXlWarn();
    state.excel = s.excel;
    $('#xl-noexcel').hidden = s.excel;
  } catch (e) {
    $('#ai-text').textContent = '관리 서버 연결 끊김';
  }
}

// ================================================================ ⚙ AI 연결 설정 + AI 상태판
// 연결 방식(Gemini / Claude / 사내 AI)·모델·키를 화면에서 고른다. .env에 저장되고 서버를 다시 켜지 않아도 바로 적용
async function openAiSettings(sel = null) {
  let s;
  try { s = await api('/api/ai/settings'); } catch (e) { toast(e.message, 'bad'); return; }
  const p = sel || s.provider;
  const info = s.providers.find((x) => x.id === p);
  const same = p === s.provider;
  const model = same ? s.model : s.defaults[p];
  const known = [...new Set([...(state.aiModels?.[p] || []), ...(s.known[p] || [])])];
  const rows = (s.status || []).map((m) => {
    const u = s.usage[m.model] || { ok: 0, fail: 0 };
    return `<tr><td><b>${esc(m.model)}</b>${m.model === s.last_model ? ' <span class="chip">마지막 응답</span>' : ''}</td>
      <td>${m.resting ? `<span class="tag warn">쉬는 중 · ${Math.ceil(m.resting / 60)}분 남음</span>` : '<span class="tag ok">사용 가능</span>'}</td>
      <td class="num">${u.ok}</td><td class="num">${u.fail}</td></tr>`;
  }).join('');
  openStaffModal('⚙ AI 연결 설정 · 상태판', `
    <div class="vlabel">연결 방식</div>
    <div class="ai-prov">${s.providers.map((x) => `<label class="${x.id === p ? 'on' : ''}"><input type="radio" name="aip" value="${x.id}" ${x.id === p ? 'checked' : ''}>
      <b>${esc(x.label)}</b>${x.paid ? '<span class="tag warn">유료</span>' : ''}${x.id === s.provider ? '<span class="chip">지금 사용 중</span>' : ''}<small>${esc(x.note)}</small></label>`).join('')}</div>
    ${info.paid ? '<p class="warn">💳 <b>Claude API는 쓴 만큼 요금이 나갑니다.</b> AI 직원의 첫 근무(화면 직접 조작)는 호출이 많아 요금이 더 듭니다. 요금과 한도는 Anthropic 콘솔에서 확인하세요.</p>' : ''}
    ${p === 'openai' ? `<label>사내 AI 주소 <small>/chat/completions 앞까지</small><input id="ai-url" value="${esc(s.base_url)}" placeholder="https://ai.사내도메인/v1"></label>` : ''}
    ${p === 'ollama' ? `<div class="ollama-box" id="ai-ollama"><p class="hint">내 PC의 Ollama를 확인하는 중…</p></div>
      <table class="ai-status"><thead><tr><th>추천 모델</th><th>받는 용량</th><th>쓰임</th><th>사진</th></tr></thead><tbody>
      ${s.ollama_recommended.map((m) => `<tr><td><code>${esc(m.name)}</code></td><td>${esc(m.size)}</td><td>${esc(m.use)}</td><td>${m.vision ? '읽음' : '—'}</td></tr>`).join('')}</tbody></table>
      <p class="sm-note">💡 무료·외부 전송 없음. PC 사양에 따라 느릴 수 있습니다.</p>` : `
    <label>API 키 <small>${s.keys[p] ? `지금 키: ${esc(s.keys[p])} — 바꿀 때만 새로 넣으세요` : p === 'openai' ? '키 없이 열려 있으면 비워 두세요' : '아직 없음'}</small>
      <input id="ai-key" type="password" autocomplete="off" placeholder="${p === 'claude' ? 'sk-ant-…' : p === 'gemini' ? 'AIza…' : '(선택)'}"></label>`}
    <div class="form-grid">
      <label>모델 (버전) <small>목록에서 고르거나 직접 입력</small><input id="ai-model" list="ai-model-list" value="${esc(model)}">
        <datalist id="ai-model-list">${known.map((m) => `<option value="${esc(m)}">`).join('')}</datalist></label>
      <label>예비 모델 <small>쉼표로 여러 개 · 막히면 차례로 사용</small><input id="ai-fb" value="${esc(same ? s.fallback : '')}" placeholder="${p === 'gemini' ? 'gemini-3.8-flash,gemini-3.5-flash-lite' : p === 'claude' ? '예: claude-sonnet-5-5' : ''}"></label>
    </div>
    ${p === 'claude' ? `<label>생각 깊이 <small>깊을수록 정확하지만 느리고 요금이 더 듭니다</small><select id="ai-effort">
      ${[['', '모델 기본값'], ['low', '빠르게 (low)'], ['medium', '보통 (medium)'], ['high', '깊게 (high)']].map(([v, l]) => `<option value="${v}" ${v === (same ? s.effort : '') ? 'selected' : ''}>${l}</option>`).join('')}</select></label>` : ''}
    <details class="tk-draft"><summary>고급 설정</summary>
      ${p === 'ollama' ? `<label>Ollama 주소 <small>다른 PC의 Ollama를 쓸 때만 바꾸세요</small><input id="ai-url" value="${esc(s.ollama_url)}"></label>` : ''}
      <label class="check"><input type="checkbox" id="ai-img" ${s.send_images ? 'checked' : ''}> 화면 사진도 AI에게 보내기 (이미지를 못 받는 모델이면 끄기)</label>
      <label class="check"><input type="checkbox" id="ai-ssl" ${s.verify_ssl ? 'checked' : ''}> 보안 인증서 확인 (사내 인증서 때문에 연결이 안 될 때만 끄기)</label></details>
    <div class="actions"><button class="ghost" id="ai-list">↻ 이 키로 쓸 수 있는 모델 받기</button><span class="spacer"></span>
      <button class="ghost" id="ai-save">저장</button><button class="primary" id="ai-save-test">저장하고 연결 확인</button></div>
    <p class="hint" id="ai-result"></p>
    <div class="vlabel">📊 AI 상태판 <a href="#" id="ai-refresh">↻</a></div>
    <div class="table-wrap"><table class="ai-status"><thead><tr><th>모델</th><th>상태</th><th class="num">오늘 성공</th><th class="num">오늘 실패</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="4" class="hint">아직 기록이 없습니다</td></tr>'}</tbody></table></div>`);
  $$('#sm-body input[name=aip]').forEach((r) => (r.onchange = () => openAiSettings(r.value)));
  $('#ai-refresh').onclick = (e) => { e.preventDefault(); openAiSettings(p); };
  if (p === 'ollama') {   // 내 PC의 Ollama 확인 (설치는 하지 않음)
    const box = $('#ai-ollama');
    const draw = async () => {
      box.innerHTML = '<p class="hint">내 PC의 Ollama를 확인하는 중…</p>';
      let o;
      try { o = await api('/api/ai/ollama'); } catch (e) { o = { running: false, models: [] }; }
      if (!o.running) {
        box.innerHTML = `<p class="warn">⚠ <b>Ollama가 설치되어 있지 않거나 꺼져 있습니다.</b> (${esc(o.url || '')})</p>
          <ol class="ollama-steps"><li><a href="https://ollama.com/download" target="_blank" rel="noopener">ollama.com</a>에서 Windows용을 내려받아 설치합니다 (무료).</li>
            <li>명령 창(PowerShell)에서 추천 모델을 받습니다: <code>ollama pull qwen3:8b</code> (수 GB, 처음 한 번)</li>
            <li>Ollama가 켜진 상태에서 아래 <b>[다시 확인]</b>을 누르고 모델을 고른 뒤 저장합니다.</li></ol>
          <button class="ghost sm" id="ol-recheck">↻ 다시 확인</button>`;
      } else {
        box.innerHTML = `<p>✅ <b>Ollama 켜져 있음</b> ${o.version ? `(버전 ${esc(o.version)})` : ''} · 받아 둔 모델 ${o.models.length}개 <button class="ghost xs" id="ol-recheck">↻</button></p>
          ${o.models.length ? `<div class="ol-models">${o.models.map((m) => `<button type="button" class="chip ol-pick" data-m="${esc(m.name)}">${esc(m.name)} <small>${m.size_gb}GB</small></button>`).join('')}</div>
            <small class="hint">누르면 모델 칸에 들어갑니다.</small>`
          : '<p class="warn">받아 둔 모델이 없습니다. 명령 창에서 <code>ollama pull qwen3:8b</code> 로 받은 뒤 다시 확인하세요.</p>'}`;
        $('#ai-model-list').innerHTML = [...new Set([...o.models.map((m) => m.name), ...known])].map((m) => `<option value="${esc(m)}">`).join('');
        $$('.ol-pick', box).forEach((b) => (b.onclick = () => { $('#ai-model').value = b.dataset.m; }));
        if (!$('#ai-model').value && o.models[0]) $('#ai-model').value = o.models[0].name;
      }
      $('#ol-recheck').onclick = draw;
    };
    draw();
  }
  const body = () => ({ provider: p, key: $('#ai-key')?.value.trim() || '', model: $('#ai-model').value.trim(), fallback: $('#ai-fb').value.trim(),
    base_url: $('#ai-url')?.value.trim(), effort: $('#ai-effort')?.value || '', send_images: $('#ai-img').checked, verify_ssl: $('#ai-ssl').checked });
  const save = async (test) => {
    const out = $('#ai-result');
    out.textContent = '저장 중…';
    try {
      const r = await api('/api/ai/settings', { body: body() });
      out.textContent = `저장했습니다: ${r.provider} · ${r.model}${r.configured ? ''
        : p === 'ollama' ? ' (Ollama가 꺼져 있어 아직 쓸 수 없습니다 — 켜면 바로 쓸 수 있습니다)' : ' (키가 없어 아직 쓸 수 없습니다)'}`;
      refreshStatus();
      if (test && r.configured) {
        out.textContent = '연결 확인 중…';
        const t = await api('/api/ai/test', { body: {} });
        out.innerHTML = `✅ <b>연결 성공</b> · ${esc(t.model)} · ${t.seconds}초 · "${esc(t.text)}"`;
      }
      toast('AI 연결 설정을 저장했습니다', 'ok');
    } catch (e) { out.textContent = `⚠ ${e.message}`; toast(e.message, 'bad'); }
  };
  $('#ai-save').onclick = () => save(false);
  $('#ai-save-test').onclick = () => save(true);
  // 모델 칸: 이미 값이 있으면 브라우저가 그 글자와 맞는 항목만 보여 줌 → 누르는 동안 비워 전체 목록을 보이고, 안 고르면 원래 값으로
  const mi = $('#ai-model');
  mi.onfocus = () => { mi.placeholder = mi.value; mi.dataset.prev = mi.value; mi.value = ''; };
  mi.onblur = () => { if (!mi.value.trim()) mi.value = mi.dataset.prev || ''; mi.placeholder = ''; };
  $('#ai-list').onclick = async () => {
    if (!same) { $('#ai-result').textContent = '먼저 이 연결 방식으로 저장한 뒤 모델 목록을 받을 수 있습니다.'; return; }
    try {
      const r = await api('/api/ai/models', { body: {} });
      (state.aiModels ||= {})[p] = r.models;
      $('#ai-model-list').innerHTML = r.models.map((m) => `<option value="${esc(m)}">`).join('');
      $('#ai-result').textContent = r.live ? `이 키로 쓸 수 있는 모델 ${r.models.length}개를 받았습니다. 모델 칸을 눌러 고르세요.` : `목록을 받지 못해 기본 목록을 보여 줍니다 (${r.error || ''})`;
    } catch (e) { toast(e.message, 'bad'); }
  };
}
$('#ai-settings').onclick = () => openAiSettings();

// ================================================================ 녹화 탭 즐겨찾기: 접속 상태 점 + 새 탭으로 열기
// 이 PC에서 접속되는지(사내망·VPN)를 서버가 확인해 점으로 보여 준다
state.siteState = {};
const isMockUrl = (u) => u.startsWith(MOCK_PREFIX);

async function checkSites() {
  if (!state.favorites.length) return;
  $('#fav-check').classList.add('loading');
  try {
    (await api('/api/favorites/check', { body: {} })).forEach((r) => (state.siteState[r.url] = r));
  } catch (e) { /* 확인 실패는 조용히 */ }
  $('#fav-check').classList.remove('loading');
  renderFavorites();
}
$('#fav-check').onclick = checkSites;

// 새 탭으로 열기 (꺼진 시험용 가상 사이트는 켠 뒤 연다)
async function openSite(f) {
  if (!isMockUrl(f.url) || state.siteState[f.url]?.state === 'ok') { window.open(f.url, '_blank', 'noopener'); return; }
  const w = window.open('about:blank', '_blank');
  try { w.document.write('<p style="font:16px sans-serif;padding:40px;color:#555">시험용 가상 시스템을 켜는 중입니다… (몇 초)</p>'); } catch (err) {}
  try { await api('/api/mock/start', { body: {} }); if (w) w.location = f.url; checkSites(); }
  catch (err) { w?.close(); toast(err.message, 'bad'); }
}

// ================================================================ 탭

function movePill() {
  const b = $(`#tabs button[data-tab="${state.tab}"]`);
  $('#nav-pill').style.opacity = b ? '' : '0';   // AI 직원 현황판처럼 메뉴에 없는 화면이면 선택 표시를 숨김
  if (b) $('#nav-pill').style.transform = `translateY(${b.offsetTop}px)`;
}

function showTab(name) {
  state.tab = name;
  document.body.dataset.tab = name;
  $$('#tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  $('#team-mini').classList.toggle('active', name === 'staff');   // AI 직원은 왼쪽 아래 카드로만 들어감
  movePill();
  $$('.tab').forEach((t) => {
    const on = t.id === `tab-${name}`;
    t.hidden = !on;
    if (on) {
      t.classList.remove('enter'); void t.offsetWidth; t.classList.add('enter');   // 애니메이션 다시 재생
      $('#page-step').textContent = t.dataset.step;
      $('#page-title').textContent = t.dataset.title;
      $('#page-lead').textContent = t.dataset.lead;
    }
  });
  $('#rec-toolbar').hidden = !['analyze', 'manual'].includes(name);
  if (name === 'guide') loadGuide();
  if (name === 'record') loadRecordings();
  if (name === 'analyze' || name === 'manual') loadRecordings().then(loadDetail);
  if (name === 'run') loadMacros().then(reattachRun);
  if (name === 'library') loadLibrary();
  if (name === 'staff') { state.staffHtml = ''; loadStaff(); }
  try { localStorage.setItem('tab', name); } catch (e) {}
}
$$('#tabs button').forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));
addEventListener('resize', movePill);

// ---------------- 사이드바 접기/펴기 (« 버튼, Ctrl+B). 상태는 기억해 둔다
function setSideCollapsed(on) {
  $('.app').classList.toggle('collapsed', on);
  const t = $('#side-toggle');
  t.textContent = on ? '»' : '«';
  t.title = on ? '메뉴 펼치기 (Ctrl+B)' : '메뉴 접기 (Ctrl+B)';
  t.setAttribute('aria-label', on ? '메뉴 펼치기' : '메뉴 접기');
  t.setAttribute('aria-expanded', String(!on));
  try { localStorage.setItem('sideCollapsed', on ? '1' : '0'); } catch (e) {}
  setTimeout(movePill, 340);   // 폭이 바뀐 뒤 선택 표시 위치 다시 맞춤
}
$('#side-toggle').onclick = () => setSideCollapsed(!$('.app').classList.contains('collapsed'));
addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b' && !e.target.closest('input, textarea, [contenteditable]')) {
    e.preventDefault();
    setSideCollapsed(!$('.app').classList.contains('collapsed'));
  }
});
try { if (localStorage.getItem('sideCollapsed') === '1') setSideCollapsed(true); } catch (e) {}

// ================================================================ 시작 화면: 사용 안내

const SECTION_ICON = { '필요한 환경': '🧰', '설치': '⬇️', '실행': '▶️', '시연': '🎯', 'AI': '🤖', '결과물': '📁', '문제': '🛟' };
let guideLoaded = false;

async function loadGuide() {
  try { $('#guide-hide').checked = localStorage.getItem('skipGuide') === '1'; } catch (e) {}
  if (guideLoaded) return;
  try {
    const g = await api('/api/guide');
    $('#guide-intro').innerHTML = g.intro;
    $('#guide-sections').innerHTML = g.sections.map((s, i) => {
      const icon = Object.entries(SECTION_ICON).find(([k]) => s.title.includes(k))?.[1] || '📌';
      return `<details class="guide-sec"><summary><span>${icon}</span>${esc(s.title)}</summary>
        <div class="guide-body table-wrap">${s.html}</div></details>`;
    }).join('');
    guideLoaded = true;
  } catch (e) { $('#guide-sections').innerHTML = `<p class="warn">사용 안내를 불러오지 못했습니다: ${esc(e.message)}</p>`; }
}

function leaveGuide(to = 'record') {
  try { localStorage.setItem('skipGuide', $('#guide-hide').checked ? '1' : '0'); } catch (e) {}
  showTab(to);
}
$('#guide-skip').onclick = () => leaveGuide('record');
$('#guide-start').onclick = () => leaveGuide('record');
$('#guide-read').onclick = () => $('#guide-how').scrollIntoView({ behavior: 'smooth', block: 'start' });

// 시연 영상: 카드를 누르면 큰 화면으로 재생
const VIDEO_SRC = { site: '/static/videos/site_demo.webm', excel: '/static/videos/excel_demo.webm' };
function openVideo(kind, title) {
  const v = $('#vplayer');
  $('#vtitle').textContent = title;
  v.src = VIDEO_SRC[kind];
  $('#vmodal').hidden = false;
  document.body.style.overflow = 'hidden';
  v.play().catch(() => {});
  $('#vclose').focus();
}
function closeVideo() {
  const v = $('#vplayer');
  v.pause(); v.removeAttribute('src'); v.load();
  $('#vmodal').hidden = true;
  document.body.style.overflow = '';
}
$$('.vcard[data-video]').forEach((c) => (c.onclick = () => openVideo(c.dataset.video, c.dataset.title)));
$('#vclose').onclick = closeVideo;
$('#vmodal').onclick = (e) => { if (e.target.id === 'vmodal') closeVideo(); };
addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('#vmodal').hidden) closeVideo(); });
// 영상 길이 표시 (메타데이터만 읽음)
Object.entries(VIDEO_SRC).forEach(([k, src]) => {
  const probe = document.createElement('video');
  probe.preload = 'metadata';
  probe.onloadedmetadata = () => {
    const d = probe.duration;
    if (Number.isFinite(d)) $(`[data-len="${k}"]`).textContent = `${Math.floor(d / 60)}:${String(Math.round(d % 60)).padStart(2, '0')}`;
  };
  probe.src = src;
});
$('#guide-hide').onchange = (e) => { try { localStorage.setItem('skipGuide', e.target.checked ? '1' : '0'); } catch (err) {} };
$$('#tab-guide [data-go]').forEach((b) => {
  b.onclick = () => leaveGuide(b.dataset.go);
  if (b.tagName !== 'BUTTON') {   // 카드도 키보드로 누를 수 있게
    b.tabIndex = 0; b.setAttribute('role', 'button');
    b.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); leaveGuide(b.dataset.go); } };
  }
});

// 시작 화면 꾸밈: 아래로 내리면 섹션이 차례로 나타남 + 마우스를 따라오는 은은한 조명
(() => {
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!calm && 'IntersectionObserver' in window) {
    const io = new IntersectionObserver((entries) => entries.forEach((en) => {
      if (en.isIntersecting) { en.target.classList.add('in'); io.unobserve(en.target); }
    }), { threshold: 0.12, rootMargin: '0px 0px -40px 0px' });
    $$('#tab-guide .g-sec').forEach((s) => { s.classList.add('reveal'); io.observe(s); });
  }
  if (calm) return;
  let raf = 0;
  const follow = (el) => el.addEventListener('pointermove', (e) => {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      const r = el.getBoundingClientRect();
      el.style.setProperty('--mx', `${e.clientX - r.left}px`);
      el.style.setProperty('--my', `${e.clientY - r.top}px`);
    });
  });
  follow($('#hero'));

  // 3D: 첫 화면 그림은 마우스 방향으로 기울고, 벗어나면 원래 비스듬한 자세로
  const hero = $('#hero'), stage = $('#hero-stage');
  hero.addEventListener('pointermove', (e) => {
    const r = hero.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width - 0.5, y = (e.clientY - r.top) / r.height - 0.5;
    stage.classList.add('live');
    stage.style.setProperty('--ry', `${(-16 + x * 22).toFixed(1)}deg`);
    stage.style.setProperty('--rx', `${(8 - y * 14).toFixed(1)}deg`);
  });
  hero.addEventListener('pointerleave', () => {
    stage.classList.remove('live');
    stage.style.removeProperty('--ry'); stage.style.removeProperty('--rx');
  });

  // 3D: 카드는 마우스 쪽으로 최대 8도 기울고, 빛이 마우스 위치에 비침
  $$('#tab-guide .steps4 li, #tab-guide .ai4-card, #tab-guide .vcard').forEach((c) => {
    c.classList.add('tilt');
    const g = document.createElement('span'); g.className = 'glare'; c.appendChild(g);
    c.addEventListener('pointermove', (e) => {
      const r = c.getBoundingClientRect();
      const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
      c.style.setProperty('--ry', `${((x - 0.5) * 16).toFixed(1)}deg`);
      c.style.setProperty('--rx', `${((0.5 - y) * 12).toFixed(1)}deg`);
      c.style.setProperty('--mx', `${(x * 100).toFixed(0)}%`);
      c.style.setProperty('--my', `${(y * 100).toFixed(0)}%`);
    });
    c.addEventListener('pointerleave', () => ['--rx', '--ry'].forEach((k) => c.style.removeProperty(k)));
  });
})();

// ================================================================ ① 녹화

const KIND_ICON = { web: '🌐', excel: '📊', window: '🖥', ai_manual: '📝' };
const KIND_NAME = { web: '웹 녹화', excel: '엑셀 녹화', window: '창 녹화 (PC 프로그램)', ai_manual: '녹화 없이 AI 작성' };

// 녹화 진행 상태 막대 (해석 → 매크로 → 매뉴얼)
function pipeline(r) {
  const done = [r.interpreted, r.macro, r.manual];
  const n = done.filter(Boolean).length;
  return `<div class="pipeline" title="해석 · 매크로 · 매뉴얼">${done.map((d) => `<span class="pdot ${d ? 'done' : ''}"></span>`).join('')}
    <small>${['녹화됨', '해석 완료', '매크로 준비', '매뉴얼 완료'][n]}</small></div>`;
}

async function loadRecordings() {
  // 평가 스크립트가 만든 eval_* 녹화는 목록에서 뺀다 (명령으로 평가를 돌렸을 때만 생김)
  state.recordings = (await api('/api/recordings')).filter((r) => !r.is_eval);
  const visible = state.recordings;
  const tbody = $('#rec-table tbody');
  tbody.innerHTML = state.recordings.map((r) => `
    <tr>
      <td class="rec-name"><b><span class="kind" title="${KIND_NAME[r.kind] || '웹 녹화'}">${KIND_ICON[r.kind] || '🌐'}</span>${esc(r.name)}<button class="rn-btn" type="button" data-rename="${esc(r.id)}" title="이름 바꾸기" aria-label="이름 바꾸기">✏️</button></b><span>${esc(r.kind === 'web' || !r.kind ? r.id : r.source)}</span></td>
      <td class="num">${r.kind === 'ai_manual' ? '-' : r.events}</td>
      <td>${esc(r.started_at.replace('T', ' '))}</td>
      <td>${r.kind === 'ai_manual' ? '<span class="tag blue">AI 작성 매뉴얼</span>' : pipeline(r)}</td>
      <td><button class="sm" data-open="${esc(r.id)}" ${r.kind === 'ai_manual' ? 'data-man="1"' : ''}>열기 →</button></td>
    </tr>`).join('');
  animateRows(tbody);
  $('#rec-empty').hidden = state.recordings.length > 0;
  $$('[data-open]', tbody).forEach((b) => (b.onclick = () => {
    state.recId = b.dataset.open;
    showTab(b.dataset.man ? 'manual' : 'analyze');   // AI 작성 매뉴얼은 바로 매뉴얼 탭으로
  }));
  $$('[data-rename]', tbody).forEach((b) => (b.onclick = () => {
    const r = state.recordings.find((x) => x.id === b.dataset.rename);
    renameRecording(r.id, r.name, loadRecordings);
  }));

  const sel = $('#rec-select');
  if (!visible.find((r) => r.id === state.recId)) state.recId = visible[0]?.id || null;
  sel.innerHTML = visible.map((r) =>
    `<option value="${esc(r.id)}" ${r.id === state.recId ? 'selected' : ''}>${r.kind && r.kind !== 'web' ? `${KIND_ICON[r.kind] || ''} ` : ''}${esc(r.name)} · ${esc(r.started_at.replace('T', ' '))}</option>`
  ).join('') || '<option value="">녹화가 없습니다</option>';
}

$('#rec-refresh').onclick = loadRecordings;
$('#rec-select').onchange = (e) => { state.recId = e.target.value; loadDetail(); };

// ---------------- 녹화 대상: [🌐 사이트] / [📊 Excel] 전환
state.recMode = 'site';
state.favorites = [];
const isExcelRec = () => state.recMode === 'excel';
// 경고는 '실제 업무 대상 + AI 켬 + 외부 AI(Gemini)'일 때만 (사내 AI로 바꿨거나 AI를 끄면 안 보임)
const externalAIOn = () => state.aiExternal !== false && useAI();
const isWindowRec = () => state.recMode === 'window';
function checkUrl() {
  $('#url-warn').hidden = state.recMode !== 'site' || $('#rec-url').value.trim().startsWith(MOCK_PREFIX) || !externalAIOn();
  $('#win-warn').hidden = !isWindowRec() || !externalAIOn();
}

function setRecMode(mode) {
  if (!['site', 'excel', 'window'].includes(mode)) mode = 'site';
  state.recMode = mode;
  const xl = mode === 'excel', win = mode === 'window';
  $('#rec-mode').dataset.mode = mode;
  $$('#rec-mode button').forEach((b) => { const on = b.dataset.mode === mode; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); });
  $('#site-panel').hidden = mode !== 'site';
  $('#xl-row').hidden = !xl;
  $('#xl-info').hidden = !xl;
  $('#win-panel').hidden = !win;
  $('#win-info').hidden = !win;
  $('#rec-start-hint').textContent = xl ? '끝나면 Excel을 닫으세요' : win ? '' : '끝나면 녹화 창을 닫으세요';
  if (xl) loadExcelFiles().then(() => { fillFileSelect($('#xl-file')); checkXlWarn(); });
  else if (win) loadWindows();
  else loadFavorites();
  checkXlWarn();
  checkUrl();
  try { localStorage.setItem('recMode', mode); } catch (e) {}
}

// ---------------- 창 녹화: 열려 있는 PC 프로그램 창 목록
async function loadWindows() {
  const sel = $('#win-select');
  const prev = sel.value;
  try {
    const wins = await api('/api/windows');
    sel.innerHTML = wins.length
      ? `<option value="">— 녹화할 창을 고르세요 (${wins.length}개) —</option>` + wins.map((w) =>
        `<option value="${w.hwnd}" ${String(w.hwnd) === prev ? 'selected' : ''}>${esc(w.title)}${w.exe ? ` · ${esc(w.exe)}` : ''}${w.minimized ? ' (최소화됨)' : ''}</option>`).join('')
      : '<option value="">열려 있는 프로그램 창이 없습니다 — 프로그램을 켠 뒤 ⟳ 새로 고침</option>';
  } catch (e) { sel.innerHTML = `<option value="">창 목록을 읽지 못했습니다: ${esc(e.message)}</option>`; }
  checkWinBrowser();
}
// 브라우저 창을 고르면 웹 녹화를 권함 (창 녹화는 위치로 누르는 단계가 많아 실행이 잘 빗나감)
const BROWSER_EXE = /(msedge|chrome|whale|firefox|iexplore|opera|brave)\.exe/i;
function checkWinBrowser() {
  const o = $('#win-select').selectedOptions[0];
  $('#win-browser').hidden = !(o && o.value && BROWSER_EXE.test(o.textContent));
}
$('#win-select').onchange = checkWinBrowser;
$('#win-refresh').onclick = loadWindows;
$$('#rec-mode button').forEach((b) => (b.onclick = () => setRecMode(b.dataset.mode)));

// ---------------- 사이트 즐겨찾기
async function loadFavorites() {
  try { state.favorites = await api('/api/favorites'); } catch (e) { state.favorites = []; }
  renderFavorites();
}

function renderFavorites() {
  const cur = $('#rec-url').value.trim();
  $('#fav-list').innerHTML = state.favorites.map((f, i) => {
    const st = state.siteState[f.url] || { state: 'checking', message: '접속 확인 중…' };
    return `
    <button type="button" class="fav ${f.url === cur ? 'on' : ''} ${st.state}" data-i="${i}" title="${esc(f.url)}\n${esc(st.message)}">
      <span class="fav-name"><span class="dot" aria-label="${esc(st.message)}"></span>${esc(f.name)}</span><small>${esc(f.url)}</small>
      <span class="fav-acts">
        <span class="x open" role="button" data-open="${i}" title="새 탭으로 열어 보기 (녹화 아님)" aria-label="${esc(f.name)} 새 탭으로 열기">↗</span>
        <span class="x" role="button" data-del="${i}" title="즐겨찾기에서 삭제" aria-label="${esc(f.name)} 삭제">✕</span>
      </span>
    </button>`;
  }).join('') || '<p class="fav-empty">즐겨찾기가 없습니다. 아래에 주소(사내 주소 포함)를 입력하고 ☆ 즐겨찾기를 누르세요.</p>';
  $$('#fav-list [data-open]').forEach((x) => (x.onclick = (e) => { e.stopPropagation(); openSite(state.favorites[+x.dataset.open]); }));
  $$('#fav-list .fav').forEach((b) => (b.onclick = (e) => {
    if (e.target.closest('[data-del],[data-open]')) return;
    $('#rec-url').value = state.favorites[+b.dataset.i].url;
    onUrlChange();
  }));
  $$('#fav-list [data-del]').forEach((x) => (x.onclick = (e) => { e.stopPropagation(); deleteFavorite(state.favorites[+x.dataset.del]); }));
  const isFav = state.favorites.some((f) => f.url === cur);
  const star = $('#fav-toggle');
  star.classList.toggle('on', isFav);
  star.textContent = isFav ? '★ 즐겨찾기됨' : '☆ 즐겨찾기';
  star.title = isFav ? '누르면 즐겨찾기에서 삭제' : '이 주소를 즐겨찾기에 추가';
}

async function deleteFavorite(f) {
  try {
    state.favorites = await api('/api/favorites/delete', { body: { url: f.url } });
    toast(`즐겨찾기에서 삭제했습니다: ${f.name}`, 'info');
  } catch (e) { toast(e.message, 'bad'); }
  renderFavorites();
}

function onUrlChange() { $('#fav-add').hidden = true; renderFavorites(); checkUrl(); }
$('#rec-url').oninput = onUrlChange;

// ☆ 누르면 이름 입력칸이 나오고, ★(이미 즐겨찾기)이면 삭제
$('#fav-toggle').onclick = () => {
  const url = $('#rec-url').value.trim();
  const fav = state.favorites.find((f) => f.url === url);
  if (fav) { deleteFavorite(fav); return; }
  if (!/^https?:\/\/\S+$/.test(url)) { toast('http:// 또는 https:// 로 시작하는 주소를 입력하세요', 'bad'); $('#rec-url').focus(); return; }
  let guess = url;
  try { const u = new URL(url); guess = u.hostname + (u.pathname !== '/' ? u.pathname : ''); } catch (e) {}
  $('#fav-name').value = guess;
  $('#fav-add').hidden = false;
  $('#fav-name').select();
};
async function saveFavorite() {
  const url = $('#rec-url').value.trim(), name = $('#fav-name').value.trim();
  try {
    state.favorites = await api('/api/favorites', { body: { url, name } });
    $('#fav-add').hidden = true;
    toast(`즐겨찾기에 추가했습니다: ${name || url}`, 'ok');
    checkSites();
  } catch (e) { toast(e.message, 'bad'); }
  renderFavorites();
}
$('#fav-save').onclick = saveFavorite;
$('#fav-name').onkeydown = (e) => { if (e.key === 'Enter') saveFavorite(); if (e.key === 'Escape') $('#fav-add').hidden = true; };
$('#fav-cancel').onclick = () => ($('#fav-add').hidden = true);

// ---------------- 엑셀 파일 목록·올리기 (녹화와 매크로 실행에서 함께 사용)
async function loadExcelFiles() {
  try { state.xlFiles = await api('/api/excel/files'); } catch (e) { state.xlFiles = []; }
}

// 파일 선택 상자 채우기 (샘플 / 올린 파일 묶음). extra: 목록에 없는 현재 값도 넣기
function fillFileSelect(sel, selected = sel.value, extra = '', extraLabel = '(녹화 때 파일)') {
  const groups = {};
  state.xlFiles.forEach((f) => (groups[f.group] ||= []).push(f));
  let html = Object.entries(groups).map(([g, fs]) =>
    `<optgroup label="${esc(g)}">${fs.map((f) => `<option value="${esc(f.path)}">${esc(f.name)}</option>`).join('')}</optgroup>`).join('');
  if (extra && !state.xlFiles.some((f) => f.path === extra)) html = `<option value="${esc(extra)}">${esc(extra.split('/').pop())} ${esc(extraLabel)}</option>` + html;
  sel.innerHTML = html || '<option value="">엑셀 파일이 없습니다</option>';
  if ([...sel.options].some((o) => o.value === selected)) sel.value = selected;
}

// 올린 파일(uploads/)을 고르면 실제 데이터 주의 문구
function checkXlWarn() { $('#xl-warn').hidden = !isExcelRec() || !$('#xl-file').value.startsWith('uploads/') || !externalAIOn(); }
$('#use-ai').addEventListener('change', () => { checkUrl(); checkXlWarn(); });
$('#xl-file').onchange = checkXlWarn;

async function uploadExcel(input) {
  const file = input.files[0];
  input.value = '';
  if (!file) return null;
  const fd = new FormData();
  fd.append('file', file);
  try {
    const res = await fetch('/api/excel/upload', { method: 'POST', body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    await loadExcelFiles();
    toast(`올렸습니다: ${data.name}`, 'ok');
    return data.path;
  } catch (e) { toast(e.message, 'bad'); return null; }
}
$('#xl-upload').onchange = async (e) => {
  const path = await uploadExcel(e.target);
  if (path) { fillFileSelect($('#xl-file'), path); checkXlWarn(); }
};

$('#rec-start').onclick = async () => {
  const name = $('#rec-name').value.trim();
  if (!name) { toast('녹화 이름을 입력하세요', 'bad'); $('#rec-name').focus(); return; }
  const mask = $('#rec-mask')?.checked !== false;   // 🔒 사진 속 개인정보 자동 가리기
  let body = { kind: 'record', name, url: $('#rec-url').value, mask };
  let onStart = null;
  if (isWindowRec()) {
    if (!$('#win-select').value) { toast('녹화할 창을 고르세요', 'bad'); return; }
    body = { kind: 'record', name, source: 'window', hwnd: $('#win-select').value, keep_values: $('#win-values').checked, mask };
    toast('고른 창에서 작업을 시연하세요. 끝나면 여기서 [■ 녹화 끝내기]', 'info');
    onStart = (jid) => {
      const pause = $('#win-pause');
      let paused = false;
      $('#win-ctl').hidden = false;
      pause.textContent = '⏸ 일시정지';
      const send = async (action) => {
        try { return await api(`/api/jobs/${jid}/control`, { body: { action } }); } catch (e) { toast(e.message, 'bad'); return null; }
      };
      pause.onclick = async () => {
        const r = await send(paused ? 'resume' : 'pause');
        if (!r) return;
        paused = r.paused;
        pause.textContent = paused ? '▶ 다시 시작' : '⏸ 일시정지';
        $('#rec-msg').textContent = paused ? '⏸ 일시정지 중 — 이 동안의 클릭은 기록하지 않습니다.' : '녹화 중… 고른 창에서 작업하세요.';
      };
      $('#win-stop').onclick = () => { send('stop'); $('#rec-msg').textContent = '녹화를 정리하는 중…'; };
    };
    setTimeout(() => { $('#rec-msg').textContent = '녹화 중… 고른 창에서 작업하세요. 끝나면 [■ 녹화 끝내기]를 누르세요.'; }, 0);
  } else if (isExcelRec()) {
    if (!state.excel) { toast('이 PC에 Microsoft Excel이 없습니다', 'bad'); return; }
    if (!$('#xl-file').value) { toast('엑셀 파일을 고르세요', 'bad'); return; }
    body = { kind: 'record', name, source: 'excel', file: $('#xl-file').value };
    toast('잠시 후 Excel이 열립니다. 작업을 마치면 Excel 창을 닫으세요', 'info');
    $('#rec-msg').textContent = '녹화 중… 작업을 마치면 Excel 창(통합 문서)을 닫으세요.';
  } else {
    toast('잠시 후 녹화용 창이 열립니다. 시연 후 그 창을 닫으세요', 'info');
    $('#rec-msg').textContent = '녹화 중… 시연을 마치면 녹화용 브라우저 창을 닫으세요.';
  }
  const job = await runJob(body, 'rec', [$('#rec-start')], '녹화', onStart);
  $('#win-ctl').hidden = true;
  $('#rec-msg').textContent = job.status === 'done' ? '저장되었습니다. 목록에서 "열기 →"를 눌러 해석하세요.' : '녹화에 실패했습니다. 로그를 확인하세요.';
  loadRecordings();
};

// ================================================================ ② 해석 / ③ 매뉴얼

async function loadDetail() {
  const has = !!state.recId;
  ['#btn-interpret', '#btn-macro', '#btn-questions', '#btn-manual'].forEach((s) => ($(s).disabled = !has));
  if (!has) {
    ['#steps-area', '#ov-area', '#vars-area', '#qa-area', '#manual-area'].forEach((s) => ($(s).hidden = true));
    $('#ana-hint').textContent = '녹화가 없습니다. 먼저 녹화하세요.';
    return;
  }
  const d = await api(`/api/recordings/${encodeURIComponent(state.recId)}`);
  $('#btn-macro').disabled = !d.steps;
  $('#btn-questions').disabled = !d.steps;
  $('#btn-manual').disabled = !d.steps;
  $('#ana-hint').textContent = d.steps ? '' : `이벤트 ${d.events}개가 녹화되어 있습니다. "① 단계 해석"을 누르세요.`;
  $('#man-hint').textContent = d.steps ? '' : '먼저 해석 탭에서 단계 해석을 하세요.';
  // 녹화 없이 AI가 쓴 매뉴얼: 해석·매크로·질문·말로 고치기는 없고, 매뉴얼 고치기·검토·물어보기·PDF만
  const aiMan = d.kind === 'ai_manual';
  ['#btn-interpret', '#btn-macro', '#btn-questions', '#btn-manual'].forEach((s) => ($(s).hidden = aiMan));
  $('#edit-card').hidden = aiMan;
  if (d.kind === 'window') {   // 창 녹화: AI 말로 고치기는 없음 (매크로는 ✏️ 매크로 고치기로)
    $('#edit-card').hidden = true;
    if (d.steps) $('#ana-hint').textContent = '🖥 창 녹화 매크로는 그 프로그램 창을 켜 둔 상태에서 실제 화면으로 실행합니다 (실행 중 마우스·키보드를 건드리지 마세요).';
  }
  if (aiMan) {
    $('#ana-hint').textContent = '녹화 없이 AI가 작성한 매뉴얼입니다. 해석할 녹화가 없으니 ③ 매뉴얼 탭에서 보고 고치세요.';
    $('#man-hint').textContent = '📝 녹화 없이 AI가 작성한 매뉴얼입니다. 실제 화면과 다른 곳은 ✏️ 수정으로 고치고, 화면 사진은 끌어다 놓아 넣으세요.';
  }
  renderSteps(d);
  renderOverview(d);
  state.detail = d;
  renderAiCards(d);
  renderVars(d.macro_data);
  renderQuestions(d.questions);
  loadManual();
}

function renderSteps(d) {
  $('#steps-area').hidden = !d.steps;
  if (!d.steps) return;
  const steps = d.steps.steps;
  $('#steps-title').textContent = `단계 ${steps.length}개`;
  $('#steps-model').textContent = d.steps.model;
  const tbody = $('#steps-table tbody');
  tbody.innerHTML = steps.map((s) => `
    <tr data-step="${s.step}">
      <td>${s.step}</td><td>${tag(s.action, 'blue')}</td><td><b>${esc(s.target)}</b></td>
      <td>${esc(s.value || s.download_filename || '')}</td><td>${esc(s.description)}</td>
      <td>${s.changes_data ? tag('데이터 변경', 'warn') : ''}</td>
    </tr>`).join('');
  animateRows(tbody);
  const img = $('#shot-img');
  const pick = (n) => {
    const s = steps.find((x) => x.step === n);
    $$('tr', tbody).forEach((tr) => tr.classList.toggle('selected', +tr.dataset.step === n));
    $('#shot-caption').textContent = `${s.step}. ${s.description}`;
    const src = s.screenshot ? `/files/recordings/${encodeURIComponent(d.id)}/${s.screenshot}` : '';
    img.classList.add('fade');
    setTimeout(() => { img.src = src; img.onload = () => img.classList.remove('fade'); }, 150);   // 부드럽게 바꾸기
  };
  $$('tr', tbody).forEach((tr) => (tr.onclick = () => pick(+tr.dataset.step)));
  if (steps.length) pick(steps[0].step);
}

// 업무·화면 개요 카드 (화면 카드를 누르면 그 화면의 첫 단계로)
function renderOverview(d) {
  const ov = d.overview;
  $('#ov-area').hidden = !ov;
  if (!ov) return;
  const ai = !String(ov.model).startsWith('규칙');
  $('#ov-model').innerHTML = `${ai ? '🤖 AI' : '⚙ 규칙 기반'} · ${esc(ov.model)}`;
  $('#ov-purpose').textContent = ov.task.purpose || '목적은 AI를 켜고 ① 단계 해석을 다시 하면 정리됩니다.';
  const chips = (label, items) => items?.length ? `<div><b>${label}</b>${items.map((x) => `<span class="chip">${esc(x)}</span>`).join('')}</div>` : '';
  $('#ov-meta').innerHTML = chips('매번 정하는 값', ov.task.inputs) + chips('결과물', ov.task.outputs)
    + (ov.task.when ? `<div><b>하는 때</b><span class="chip">${esc(ov.task.when)}</span></div>` : '');
  $('#ov-screens').innerHTML = ov.screens.map((s, i) => `
    <button class="ov-screen" data-step="${s.steps[0]}">
      ${s.screenshot ? `<img src="/files/recordings/${encodeURIComponent(d.id)}/${esc(s.screenshot)}" alt="">` : '<div class="ov-noimg">📄</div>'}
      <span class="ov-no">${i + 1}</span>
      <b>${esc(s.name)}</b>
      <small>${s.steps.length > 1 ? `${s.steps[0]}~${s.steps[s.steps.length - 1]}단계` : `${s.steps[0]}단계`}</small>
      <span class="ov-desc">${esc(s.description)}</span>
    </button>`).join('');
  $$('#ov-screens .ov-screen').forEach((b) => (b.onclick = () => {
    const tr = $(`#steps-table tbody tr[data-step="${b.dataset.step}"]`);
    if (tr) { tr.click(); tr.scrollIntoView({ behavior: 'smooth', block: 'center' }); }
  }));
}

function renderVars(m) {
  $('#vars-area').hidden = !m;
  if (!m) return;
  $('#vars-table tbody').innerHTML = m.variables.map((v) => `
    <tr><td><b>${esc(v.name)}</b></td><td>${esc(v.description)}</td><td>${esc(v.recorded_value)}</td>
    <td>${tag(v.default_rule, 'blue')}</td><td>${esc(ruleExample(v))}</td><td>${v.steps.join(', ')}</td></tr>`).join('')
    || '<tr><td colspan="6" class="empty">변수 없음</td></tr>';
  $('#fixed-table tbody').innerHTML = m.fixed.map((f) =>
    `<tr><td>${f.step}</td><td>${esc(f.value)}</td><td>${esc(f.reason)}</td></tr>`).join('')
    || '<tr><td colspan="3" class="empty">고정값 없음</td></tr>';
  animateRows($('#vars-table tbody'));
  $('#vars-undo').hidden = !m.edited_at;
  closeVarsEditor(); $('#vars-ai-box').hidden = true;
}

// ---------------- 🔧 변수 고치기 (해석 탭): ✏️ 직접 고치기 · 💬 AI에게 말해서 고치기 (AI 변경안은 확인 후 적용)
const varsMid = () => state.detail?.macro_data?.id || state.recId;
function closeVarsEditor() { $('#vars-editor').hidden = true; $('#vars-editor').innerHTML = ''; $('#vars-view').hidden = false; $('#vars-edit').disabled = false; }
async function afterVarsSaved(r) {
  toast(`변수를 고쳤습니다 (변수 ${r.variables}개 · 고정 ${r.fixed}개)${r.manual_synced ? ' · 매뉴얼 처리 순서도 맞춤' : ''}`, 'ok');
  await loadDetail();
  if (state.macro?.id === varsMid()) loadMacro();
}
async function saveVarsPlan(plan, note) {
  const r = await api(`/api/macros/${encodeURIComponent(varsMid())}/vars`, { method: 'PUT', body: { plan, note } });
  await afterVarsSaved(r);
}
async function openVarsEditor(proposed) {
  let d;
  try { d = await api(`/api/macros/${encodeURIComponent(varsMid())}/vars`); } catch (e) { toast(e.message, 'bad'); return; }
  if (!d.candidates.length) { toast('이 매크로에는 변수로 정할 수 있는 입력 단계가 없습니다', 'bad'); return; }
  const plan = proposed || d.plan;
  const byStep = {};
  plan.variables.forEach((v) => v.steps.forEach((n) => (byStep[n] = v)));
  const reason = Object.fromEntries((plan.fixed || []).map((f) => [f.step, f.reason || '']));
  const rows = d.candidates.map((c) => {
    const v = byStep[c.step];
    const lock = c.password || c.file;
    return `<tr data-step="${c.step}" class="${v ? '' : 've-fixed'}">
      <td>${c.step}</td><td>${tag(c.action)}</td><td>${esc(c.target)}</td>
      <td class="ve-val">${c.password ? '<span class="me-ro">(비밀번호)</span>' : esc(c.value)}</td>
      <td><select data-f="mode" ${lock ? 'disabled' : ''} aria-label="변수 또는 고정">
        <option value="var" ${v ? 'selected' : ''}>변수</option><option value="fixed" ${v ? '' : 'selected'}>고정</option></select>
        ${lock ? `<small class="hint">${c.password ? '비밀번호는 늘 변수' : '입력 파일은 늘 변수'}</small>` : ''}</td>
      <td><input data-f="name" value="${esc(v ? v.name : (c.var || c.target).replace(/\s+/g, ''))}" aria-label="변수 이름"></td>
      <td>${lock ? `<span class="me-ro">${c.password ? '직접 입력' : '파일 고르기'}</span>`
        : `<input data-f="rule" list="ve-rules" value="${esc(v ? v.default_rule : 'recorded')}" aria-label="기본값 규칙">`}</td>
      <td><input data-f="desc" value="${esc(v ? v.description : '')}" placeholder="${esc(c.target)} 값" aria-label="설명"></td>
      <td hidden><input data-f="reason" value="${esc(reason[c.step] || c.reason || '')}"></td></tr>`;
  }).join('');
  $('#vars-view').hidden = true; $('#vars-edit').disabled = true; $('#vars-ai-box').hidden = true;
  const box = $('#vars-editor');
  box.hidden = false;
  box.innerHTML = `
    <p class="hint">${proposed ? '🤖 AI 변경안을 채워 두었습니다. ' : ''}이름이 같은 변수는 하나로 묶입니다.</p>
    <div class="table-wrap"><table class="me-table ve-table"><thead><tr><th>#</th><th>동작</th><th>대상</th><th>녹화값</th><th>구분</th><th>변수 이름</th><th>기본값 규칙</th><th>설명</th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    <datalist id="ve-rules">${d.rule_options.map((r) => `<option value="${esc(r)}">`).join('')}</datalist>
    <label class="me-note">무엇을 고쳤나요? <small>(선택)</small><input id="ve-note" maxlength="200" placeholder="예: 업체명은 고정, 기간은 지난달로"></label>
    <div class="actions"><button type="button" class="ghost" id="ve-cancel">취소</button><button type="button" class="primary" id="ve-save">저장</button></div>`;
  const sync = (tr) => {
    const fixed = $('[data-f="mode"]', tr).value === 'fixed';
    tr.classList.toggle('ve-fixed', fixed);
    $$('[data-f="name"],[data-f="rule"],[data-f="desc"]', tr).forEach((i) => (i.disabled = fixed));
  };
  $$('#vars-editor tr[data-step]').forEach((tr) => { sync(tr); $('[data-f="mode"]', tr).onchange = () => sync(tr); });
  $('#ve-cancel').onclick = closeVarsEditor;
  $('#ve-save').onclick = async () => {
    const vars = [], fixed = [], byName = {};
    for (const tr of $$('#vars-editor tr[data-step]')) {
      const n = +tr.dataset.step, f = (k) => $(`[data-f="${k}"]`, tr);
      if (f('mode').value === 'fixed') { fixed.push({ step: n, reason: f('reason').value }); continue; }
      const name = f('name').value.replace(/[\s{}="']+/g, '');
      if (!name) { toast(`${n}단계의 변수 이름을 적어 주세요`, 'bad'); f('name').focus(); return; }
      let v = byName[name];
      if (!v) { v = byName[name] = { name, description: '', default_rule: '', steps: [] }; vars.push(v); }
      v.steps.push(n);
      v.description ||= f('desc').value.trim();
      v.default_rule ||= (f('rule')?.value || '').trim();
    }
    try { await saveVarsPlan({ variables: vars, fixed }, $('#ve-note').value); } catch (e) { toast(e.message, 'bad'); }
  };
}
$('#vars-edit').onclick = () => openVarsEditor();
$('#vars-ai').onclick = () => {
  if (!useAI()) { toast('왼쪽 아래 "AI 사용"을 켜야 AI에게 말해서 고칠 수 있습니다. AI 없이 고치려면 ✏️ 직접 고치기를 쓰세요.', 'bad'); return; }
  closeVarsEditor();
  const box = $('#vars-ai-box');
  box.hidden = !box.hidden; $('#vars-ai-result').innerHTML = '';
  if (!box.hidden) $('#vars-ai-req').focus();
};
$('#vars-ai-cancel').onclick = () => ($('#vars-ai-box').hidden = true);
$('#vars-ai-go').onclick = async () => {
  const req = $('#vars-ai-req').value.trim();
  if (!req) { toast('무엇을 고칠지 적어 주세요', 'bad'); return; }
  const btn = $('#vars-ai-go'), out = $('#vars-ai-result');
  btn.disabled = true; out.innerHTML = '<p class="hint">🤖 AI가 변경안을 만드는 중… (10~30초)</p>';
  try {
    const r = await api(`/api/macros/${encodeURIComponent(varsMid())}/vars/ai`, { body: { request: req } });
    state.varsProposal = r.plan;
    out.innerHTML = `<div class="vars-prop">
      ${r.summary ? `<p><b>AI:</b> ${esc(r.summary)}</p>` : ''}
      ${r.changes.length ? `<ul>${r.changes.map((c) => `<li>${esc(c)}</li>`).join('')}</ul>` : '<p class="hint">바뀌는 것이 없습니다. 요청을 조금 더 구체적으로 적어 보세요 (예: 단계 번호·값).</p>'}
      ${r.notes.length ? `<p class="hint">⚠ ${r.notes.map(esc).join(' · ')}</p>` : ''}
      <div class="actions"><button type="button" class="ghost" id="vp-edit">✏️ 표에서 더 고치기</button>
        <button type="button" class="primary" id="vp-apply" ${r.changes.length ? '' : 'disabled'}>이대로 적용</button></div></div>`;
    $('#vp-edit').onclick = () => openVarsEditor(state.varsProposal);
    $('#vp-apply').onclick = async () => {
      try { await saveVarsPlan(state.varsProposal, `AI에게 말해서 고침: ${req}`); } catch (e) { toast(e.message, 'bad'); }
    };
  } catch (e) { out.innerHTML = `<p class="warn">${esc(e.message)}</p>`; }
  finally { btn.disabled = false; }
};
$('#vars-undo').onclick = async () => {
  try { await api(`/api/macros/${encodeURIComponent(varsMid())}/undo`, { body: {} }); toast('이전 매크로로 되돌렸습니다', 'ok'); await loadDetail(); }
  catch (e) { toast(e.message, 'bad'); }
};

// 기본값 규칙 예시 (화면 표시용, 실제 계산은 실행 시 서버에서)
function ruleExample(v) {
  const fmt = (d) => d.toISOString().slice(0, 10);
  const t = new Date(); t.setMinutes(t.getMinutes() - t.getTimezoneOffset());
  const m = /^today([+-]\d+)?$/.exec(v.default_rule);
  if (m) { t.setDate(t.getDate() + (+m[1] || 0)); return fmt(t); }
  if (v.default_rule === 'month_start') { t.setDate(1); return fmt(t); }
  if (v.default_rule === 'prev_month_end') { t.setDate(0); return fmt(t); }
  if (v.default_rule === 'prev_month_start') { t.setDate(0); t.setDate(1); return fmt(t); }
  if (v.default_rule === 'recorded') return v.recorded_value;
  return '(실행할 때 입력)';
}

$('#btn-interpret').onclick = async () => {
  const job = await runJob({ kind: 'interpret', rid: state.recId, use_ai: useAI() }, 'ana', [$('#btn-interpret'), $('#btn-macro')], '단계 해석');
  if (job.status === 'done') loadDetail();
};
$('#btn-macro').onclick = async () => {
  const job = await runJob({ kind: 'macro', rid: state.recId, use_ai: useAI() }, 'ana', [$('#btn-macro'), $('#btn-interpret')], '매크로 생성');
  if (job.status === 'done') { await loadDetail(); $('#vars-area').scrollIntoView({ behavior: 'smooth' }); }
};

function renderQuestions(qs) {
  $('#qa-area').hidden = !qs.length;
  $('#qa-form').innerHTML = qs.map((q) => `
    <div class="qa">
      <div class="q">${tag(q.kind, q.kind === '예외 상황' ? 'warn' : 'blue')} ${esc(q.question)}
        ${q.why ? `<div class="why">${esc(q.why)}</div>` : ''}</div>
      <textarea name="${esc(q.id)}" placeholder="답변">${esc(q.answer)}</textarea>
    </div>`).join('');
  $('#qa-saved').textContent = '';
}

// ---------------- 매뉴얼 보기 + 부분 수정
async function loadManual() {
  if (!state.recId) return;   // 녹화가 하나도 없을 때
  renderManual(await api(`/api/manuals/${encodeURIComponent(state.recId)}`));
  loadCriteria();
  loadBrief();
}

// ---------------- 📋 판단 기준 → 매크로·매뉴얼 자동 반영 (AI 없이)
async function loadCriteria() {
  const box = $('#crit-area');
  if (!state.recId || state.detail?.kind === 'ai_manual') { box.hidden = true; return; }
  try { state.crit = await api(`/api/manuals/${encodeURIComponent(state.recId)}/criteria-items`); } catch (e) { box.hidden = true; return; }
  box.hidden = !state.crit.has_manual && !state.crit.has_macro;
  $('#crit-msg').textContent = state.crit.has_macro ? '' : '매크로가 없어 설명만 적을 수 있습니다 (② 해석에서 매크로를 만들면 단계에 연결 가능)';
  renderCriteria();
}
function readCriteria() {
  $$('#crit-list .crit-row').forEach((row) => {
    const it = state.crit.items[+row.dataset.i];
    $$('[data-ck]', row).forEach((el) => (it[el.dataset.ck] = el.value));
  });
}
function renderCriteria() {
  const c = state.crit;
  const stepOpts = (cur) => `<option value="">연결 안 함 (설명만)</option>` + c.steps.map((s) =>
    `<option value="${esc(s.uid)}" ${s.uid === cur ? 'selected' : ''}>${s.step}. ${esc(s.description).slice(0, 40)}</option>`).join('');
  const actOpts = (it) => {
    const st = c.steps.find((s) => s.uid === it.uid);
    const ok = st ? st.allowed : ['note'];
    return ok.map((a) => `<option value="${a}" ${a === it.action ? 'selected' : ''}>${esc(c.actions[a])}</option>`).join('');
  };
  $('#crit-list').innerHTML = c.items.length ? c.items.map((it, i) => {
    const st = c.steps.find((s) => s.uid === it.uid);
    const needVal = it.action === 'value' || it.action === 'wait';
    return `<div class="crit-row" data-i="${i}">
      <textarea data-ck="text" rows="2" placeholder="판단 기준 (예: 담당자는 품질팀 박예시로 넣는다 / 부적합이 없으면 보고하지 않는다)">${esc(it.text)}</textarea>
      <div class="crit-link">
        <label>매크로 단계<select data-ck="uid" ${c.has_macro ? '' : 'disabled'}>${stepOpts(it.uid)}</select></label>
        <label>반영<select data-ck="action" ${st ? '' : 'disabled'}>${actOpts(it)}</select></label>
        <label ${needVal ? '' : 'hidden'}>${it.action === 'wait' ? '초' : '값'}<input data-ck="value" value="${esc(it.value)}"
          placeholder="${it.action === 'wait' ? '예: 2' : st?.secret ? '(비밀번호는 넣지 마세요)' : `지금: ${esc(st?.var ? `변수 ${st.var}` : st?.value || '')}`}"></label>
        <button type="button" class="me-b danger" data-cdel title="지우기">🗑</button>
      </div></div>`;
  }).join('') : '<p class="hint">아직 판단 기준이 없습니다. ＋ 판단 기준 추가를 누르세요.</p>';
  $$('#crit-list .crit-row').forEach((row) => {
    const i = +row.dataset.i;
    $('[data-ck="uid"]', row).onchange = () => { readCriteria(); const it = c.items[i]; it.action = it.uid ? (it.action === 'note' ? 'note' : it.action) : 'note'; renderCriteria(); };
    $('[data-ck="action"]', row).onchange = () => { readCriteria(); renderCriteria(); };
    $('[data-cdel]', row).onclick = () => { readCriteria(); c.items.splice(i, 1); renderCriteria(); };
  });
}
$('#crit-add').onclick = () => { readCriteria(); state.crit.items.push({ text: '', uid: '', action: 'note', value: '' }); renderCriteria(); $$('#crit-list textarea').pop()?.focus(); };
$('#crit-save').onclick = async () => {
  readCriteria();
  try {
    const r = await api(`/api/manuals/${encodeURIComponent(state.recId)}/criteria-items`, { method: 'PUT', body: { items: state.crit.items } });
    toast(`판단 기준 ${r.items}개 저장${r.macro_changes.length ? ` · 매크로 반영: ${r.macro_changes.join(', ')}` : ''}${r.manual_synced ? ' · 매뉴얼 반영' : ''}`, 'ok');
    renderManual(r.manual); loadCriteria();
  } catch (e) { toast(e.message, 'bad'); }
};

function renderManual(m) {
  state.manual = m;
  $('#manual-area').hidden = !m.exists;
  $('#manual-pdf').hidden = !m.exists;
  if (!m.exists) return;
  $('#manual-pdf').href = `/api/manuals/${encodeURIComponent(state.recId)}/pdf`;
  $('#manual-pdf').onclick = (e) => { e.preventDefault(); openPrivacy(state.recId); };   // 🔒 반출 전 가리기 확인
  $('#manual-edited').hidden = !m.edited;
  $('#manual-undo').hidden = !m.history;
  $('#manual-undo').title = `보관된 이전 버전 ${m.history}개`;
  $('#manual-view').innerHTML = m.blocks.map((b, i) => `
    <section class="mblock" data-i="${i}">
      <div class="mtools">
        <button class="ghost sm" data-edit="${i}" title="이 부분 고치기">✏️ 수정</button>
        ${i > 0 ? `<button class="ghost sm danger" data-del="${i}" title="이 부분 지우기 (되돌리기 가능)">🗑 삭제</button>` : ''}
      </div>
      <div class="mbody">${b.html}</div>
    </section>`).join('');
  $$('#manual-view [data-edit]').forEach((b) => (b.onclick = () => editBlock(+b.dataset.edit)));
  $$('#manual-view [data-del]').forEach((b) => (b.onclick = () => deleteBlock(+b.dataset.del)));
}

// 조각 하나 지우기: 바로 지우고, 알림의 '되돌리기'나 ↶ 이전 버전으로 복구
async function deleteBlock(i) {
  const blocks = state.manual.blocks.map((b) => b.md);
  const first = blocks[i].trim().split('\n')[0].replace(/[#*`]/g, '').trim().slice(0, 30);
  blocks.splice(i, 1);
  const sec = $(`#manual-view .mblock[data-i="${i}"]`);
  if (sec) { sec.classList.add('removing'); await sleep(250); }
  const saved = await saveManual(blocks.join(''), null, `삭제했습니다: ${first}`, true);
  if (!saved) renderManual(state.manual);   // 검토 창에서 '돌아가서 고치기'를 고르면 원래대로
}

// ---- 매뉴얼 조각의 이미지: 글과 따로 보여 주고, 끌어다 놓기·선택·붙여넣기로 바꾼다
const IMG_LINE = /^(\s*)!\[([^\]]*)\]\(([^)]+)\)\s*$/;
const imgUrl = (src) => src.replace(/^\.\.\/recordings\//, '/files/recordings/');

async function uploadManualImage(file) {
  if (!file || !/^image\//.test(file.type)) { toast('이미지 파일(PNG, JPG 등)만 넣을 수 있습니다', 'bad'); return null; }
  const fd = new FormData();
  fd.append('file', file, file.name || 'capture.png');
  try {
    const res = await fetch(`/api/manuals/${encodeURIComponent(state.recId)}/images`, { method: 'POST', body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    return data.path;
  } catch (e) { toast(e.message, 'bad'); return null; }
}

// 조각 하나를 편집 상자로 바꾼다 (글은 입력칸, 이미지는 아래 썸네일)
function editBlock(i) {
  const sec = $(`#manual-view .mblock[data-i="${i}"]`);
  if (!sec || sec.classList.contains('editing')) return;
  const md = state.manual.blocks[i].md.replace(/\s+$/, '');
  const images = [];
  const text = md.split('\n').filter((line) => {
    const m = IMG_LINE.exec(line);
    if (m) images.push({ indent: m[1], alt: m[2], src: m[3] });
    return !m;
  }).join('\n').replace(/\n{3,}/g, '\n\n').replace(/\s+$/, '');
  const isStep = /^\d+\. /.test(md);
  const indent = images[0]?.indent ?? (isStep ? '    ' : '');
  const altBase = isStep ? `${md.match(/^(\d+)\./)[1]}단계` : '이미지';

  sec.classList.add('editing');
  sec.innerHTML = `
    <textarea aria-label="매뉴얼 ${i + 1}번째 부분 글">${esc(text)}</textarea>
    <div class="mimgs" aria-label="이미지"></div>
    <div class="medit-actions">
      <button class="primary sm" data-save>저장</button>
      <button class="ghost sm" data-cancel>취소</button>
      <span class="hint">이미지는 아래 칸에 <b>끌어다 놓기 · 눌러서 선택 · Ctrl+V 붙여넣기</b> · 저장 Ctrl+Enter · 취소 Esc</span>
    </div>`;
  const ta = $('textarea', sec);
  const gal = $('.mimgs', sec);
  const fit = () => { ta.style.height = 'auto'; ta.style.height = `${Math.max(90, ta.scrollHeight + 4)}px`; };

  // 드롭·선택·붙여넣기 공통: 파일 → 업로드 → k번째 이미지 바꾸기(k가 없으면 추가)
  const put = async (file, k = null) => {
    const card = k === null ? $('.mimg.add', gal) : $(`.mimg[data-k="${k}"]`, gal);
    card?.classList.add('uploading');
    const path = await uploadManualImage(file);
    card?.classList.remove('uploading');
    if (!path) return;
    if (k === null) images.push({ indent, alt: `${altBase} 이미지`, src: path });
    else images[k].src = path;
    drawGallery();
    toast(k === null ? '이미지를 추가했습니다 (저장을 눌러야 반영)' : '이미지를 바꿨습니다 (저장을 눌러야 반영)', 'ok');
  };
  const dropZone = (el, k) => {
    el.ondragover = (e) => { e.preventDefault(); el.classList.add('over'); };
    el.ondragleave = () => el.classList.remove('over');
    el.ondrop = (e) => { e.preventDefault(); el.classList.remove('over'); const f = e.dataTransfer.files[0]; if (f) put(f, k); };
    const inp = $('input[type=file]', el);
    el.onclick = (e) => { if (!e.target.closest('.mimg-x')) inp.click(); };
    inp.onchange = () => { if (inp.files[0]) put(inp.files[0], k); inp.value = ''; };
  };
  function drawGallery() {
    gal.innerHTML = images.map((im, k) => `
      <figure class="mimg" data-k="${k}" title="끌어다 놓거나 눌러서 이미지 바꾸기">
        <img src="${esc(imgUrl(im.src))}" alt="${esc(im.alt)}">
        <figcaption>🔄 끌어다 놓기 · 눌러서 바꾸기</figcaption>
        <button class="mimg-x" type="button" title="이 이미지 빼기" aria-label="이미지 빼기">✕</button>
        <input type="file" accept="image/*" hidden>
      </figure>`).join('') + `
      <div class="mimg add" title="이미지 추가">
        <span>＋</span><b>이미지 추가</b><small>끌어다 놓기 · 클릭 · Ctrl+V</small>
        <input type="file" accept="image/*" hidden>
      </div>`;
    $$('.mimg[data-k]', gal).forEach((el) => {
      const k = +el.dataset.k;
      dropZone(el, k);
      $('.mimg-x', el).onclick = (e) => { e.stopPropagation(); images.splice(k, 1); drawGallery(); };
    });
    dropZone($('.mimg.add', gal), null);
  }
  drawGallery();

  // 입력칸에 이미지를 끌어다 놓거나 붙여넣으면 이미지 추가
  ta.ondragover = (e) => { if ([...e.dataTransfer.items].some((it) => it.kind === 'file')) e.preventDefault(); };
  ta.ondrop = (e) => { const f = e.dataTransfer.files[0]; if (f) { e.preventDefault(); put(f); } };
  sec.onpaste = (e) => {
    const item = [...(e.clipboardData?.items || [])].find((it) => it.type.startsWith('image/'));
    if (item) { e.preventDefault(); put(item.getAsFile()); }
  };
  ta.oninput = fit; fit(); ta.focus();

  $('[data-cancel]', sec).onclick = () => renderManual(state.manual);
  $('[data-save]', sec).onclick = async () => {
    const blocks = state.manual.blocks.map((b) => b.md);
    const imgMd = images.map((im) => `\n\n${im.indent}![${im.alt}](${im.src})`).join('');
    blocks[i] = ta.value.replace(/\s+$/, '') + imgMd + '\n\n';
    await saveManual(blocks.join(''), i);
  };
  sec.onkeydown = (e) => { if (e.key === 'Escape') renderManual(state.manual); if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) $('[data-save]', sec).click(); };
}

// 저장 전에 검토 (코드 검사 + AI 검사). 문제가 있으면 창으로 보여 주고 고르게 한다. 저장했으면 true
async function saveManual(markdown, flashIndex = null, message = '매뉴얼을 저장했습니다 (이전 내용은 보관됨)', undoable = false) {
  if (!(await reviewBeforeSave(markdown))) return false;
  try {
    const m = await api(`/api/manuals/${encodeURIComponent(state.recId)}`, { method: 'PUT', body: { markdown } });
    renderManual(m);
    toast(message, 'ok', undoable ? { label: '되돌리기', onClick: undoManual } : null);
    if (flashIndex !== null) $(`#manual-view .mblock[data-i="${flashIndex}"]`)?.classList.add('saved');
    return true;
  } catch (e) { toast(e.message, 'bad'); return false; }
}

// 1) 코드 검사는 바로 받는다  2) AI 검사는 기다리는 창을 띄우고, '건너뛰기'를 누르면 코드 검사 결과로 진행
async function reviewBeforeSave(markdown) {
  const url = `/api/manuals/${encodeURIComponent(state.recId)}/review`;
  let r;
  try { r = await api(url, { body: { markdown, use_ai: false } }); }
  catch (e) { return true; }   // 검토가 실패해도 저장은 막지 않음
  if (useAI() && state.hasKey) {
    const ctrl = new AbortController();
    $('#review-main').hidden = true;
    $('#review-wait').hidden = false;
    $('#review-modal').hidden = false;
    $('#review-skip').focus();
    const skipped = new Promise((res) => { $('#review-skip').onclick = () => { ctrl.abort(); res(null); }; });
    const asked = fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: ctrl.signal,
      body: JSON.stringify({ markdown, use_ai: true }) })
      .then((res) => (res.ok ? res.json() : null)).catch(() => null);
    const ar = await Promise.race([asked, skipped]);
    $('#review-wait').hidden = true;
    $('#review-main').hidden = false;
    $('#review-modal').hidden = true;
    if (ar) r = ar;
    else r = { ...r, ai_error: r.ai_error || 'AI 검토를 건너뛰었습니다' };
  }
  if (!r.issues.length) return true;
  return showReview(r);
}

// 어느 모델이 답했는지 (가벼운 예비 모델이면 그렇다고 알려 줌)
function modelNote(m) {
  if (!m) return '';
  return /lite/i.test(m) ? ` (${m} · 혼잡해서 가벼운 예비 모델이 답함)` : ` (${m})`;
}

function showReview(r) {
  return new Promise((resolve) => {
    const lv = { 위험: 'bad', 주의: 'warn', 참고: 'blue' };
    $('#review-sub').textContent = `수정 때문에 생길 수 있는 문제 ${r.issues.length}개 · 검사: 코드${r.ai_used ? ` + AI${modelNote(r.ai_model)}` : ''}`
      + (r.ai_error ? ` (AI 검사 안 됨: ${r.ai_error})` : '');
    $('#review-list').innerHTML = r.issues.map((i) => `<li>${tag(i.level, lv[i.level] || '')}
      ${i.where ? `<b>${esc(i.where)}</b>` : ''} ${esc(i.message)} <small>${esc(i.by)}</small></li>`).join('');
    $('#review-modal').hidden = false;
    const done = (v) => { $('#review-modal').hidden = true; resolve(v); };
    $('#review-ok').onclick = () => done(true);
    $('#review-back').onclick = () => done(false);
    $('#review-back').focus();
  });
}

async function undoManual() {
  try {
    renderManual(await api(`/api/manuals/${encodeURIComponent(state.recId)}/undo`, { body: {} }));
    toast('이전 버전으로 되돌렸습니다', 'ok');
  } catch (e) { toast(e.message, 'bad'); }
}

// 전체 편집: 매뉴얼 전체를 한 번에 고치기
$('#manual-edit-all').onclick = () => {
  const view = $('#manual-view');
  if (view.querySelector('.mblock.editing.all')) return;
  view.innerHTML = `<section class="mblock editing all"><textarea aria-label="매뉴얼 전체">${esc(state.manual.markdown)}</textarea>
    <div class="medit-actions"><button class="primary sm" data-save>전체 저장</button><button class="ghost sm" data-cancel>취소</button>
    <span class="hint">Ctrl+Enter 저장 · Esc 취소</span></div></section>`;
  const ta = $('textarea', view);
  ta.style.height = `${Math.min(innerHeight * 0.7, Math.max(300, ta.scrollHeight + 4))}px`;
  ta.focus();
  $('[data-cancel]', view).onclick = () => renderManual(state.manual);
  $('[data-save]', view).onclick = () => saveManual(ta.value);
  ta.onkeydown = (e) => { if (e.key === 'Escape') renderManual(state.manual); if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) saveManual(ta.value); };
};

// PDF는 만드는 데 몇 초 걸리므로 버튼에 진행 표시
$('#manual-pdf').onclick = async (e) => {
  e.preventDefault();
  const a = e.currentTarget;
  if (a.classList.contains('loading')) return;
  a.classList.add('loading');
  const label = a.textContent;
  a.textContent = 'PDF 만드는 중…';
  try {
    const res = await fetch(a.href);
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
    const blob = await res.blob();
    const cd = res.headers.get('Content-Disposition') || '';
    const m = /filename\*=UTF-8''([^;]+)/i.exec(cd);
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = m ? decodeURIComponent(m[1]) : '매뉴얼.pdf';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 5000);
    toast('PDF를 내려받았습니다', 'ok');
  } catch (err) { toast(`PDF 실패: ${err.message}`, 'bad'); }
  finally { a.classList.remove('loading'); a.textContent = label; }
};

// ================================================================ AI: 매뉴얼에 물어보기 / 말로 고치기

const aiOn = () => state.hasKey && useAI();

function renderAiCards(d) {
  $('#chat-card').hidden = !d.steps;
  $('#edit-card').hidden = !d.macro_data;
  const off = !aiOn();
  $('#chat-off').hidden = !off; $('#edit-off').hidden = !off;
  ['#chat-q', '#chat-send', '#edit-req', '#edit-run'].forEach((s) => ($(s).disabled = off));
  // 시험 실행에 필요한 '직접 입력' 변수 (비밀번호 등)
  const secrets = (d.macro_data?.variables || []).filter((v) => v.default_rule === '직접 입력' || v.recorded_value === '***');
  $('#edit-vars').innerHTML = secrets.map((v) => `<label>${esc(v.name)} <small>바꾼 매크로 시험 실행에 필요 (저장하지 않음)</small>
    <input type="password" data-evar="${esc(v.name)}" autocomplete="off"></label>`).join('');
  $('#edit-result').innerHTML = '';
  $('#edit-job').hidden = true;
  if (d.steps) loadChat();
}
$('#use-ai').addEventListener('change', () => state.detail && renderAiCards(state.detail));

// ---- 매뉴얼에 물어보기
const BASIS_TAG = { '근거 있음': 'ok', '일부 추정': 'warn', '추정': 'bad', '일반 지식': 'blue' };
function chatItemHtml(c, i) {
  return `<div class="chat-q">${esc(c.question)}</div>
    <div class="chat-a">
      <div class="chat-meta">${tag(c.basis, BASIS_TAG[c.basis] || '')}${(c.refs || []).map((r) => `<span class="chip">${esc(r)}</span>`).join('')}${c.model ? `<small class="chat-model">${esc(modelNote(c.model).trim())}</small>` : ''}</div>
      <div class="chat-text">${esc(c.answer).replace(/\n/g, '<br>')}</div>
      ${c.add_to_manual ? `<div class="chat-add"><span>📌 ${esc(c.add_to_manual)}</span>
        <button class="sm" data-add="${i}">매뉴얼 판단 기준에 추가</button></div>` : ''}
    </div>`;
}
async function loadChat() {
  if (!state.recId) { state.chat = []; renderChat(); return; }
  try { state.chat = await api(`/api/manuals/${encodeURIComponent(state.recId)}/chat`); } catch (e) { state.chat = []; }
  renderChat();
}
function renderChat() {
  const log = $('#chat-log');
  log.innerHTML = state.chat.map(chatItemHtml).join('') || '<p class="hint chat-empty">아직 질문이 없습니다. 아래에 궁금한 것을 적어 보세요.</p>';
  $$('[data-add]', log).forEach((b) => (b.onclick = async () => {
    const c = state.chat[+b.dataset.add];
    try {
      renderManual(await api(`/api/manuals/${encodeURIComponent(state.recId)}/criteria`, { body: { text: c.add_to_manual } }));
      toast('매뉴얼 "판단 기준"에 추가했습니다 (되돌리기 가능)', 'ok', { label: '되돌리기', onClick: undoManual });
      b.disabled = true; b.textContent = '추가함';
    } catch (e) { toast(e.message, 'bad'); }
  }));
  log.scrollTop = log.scrollHeight;
}
$('#chat-form').onsubmit = async (e) => {
  e.preventDefault();
  const q = $('#chat-q').value.trim();
  if (!q) return;
  $('#chat-q').value = '';
  const log = $('#chat-log');
  $('.chat-empty', log)?.remove();
  log.insertAdjacentHTML('beforeend', `<div class="chat-q">${esc(q)}</div><div class="chat-a pending"><span class="dots"><i></i><i></i><i></i></span> 매뉴얼과 녹화를 살펴보는 중…</div>`);
  log.scrollTop = log.scrollHeight;
  $('#chat-send').classList.add('loading'); $('#chat-send').disabled = true;
  try {
    const item = await api(`/api/manuals/${encodeURIComponent(state.recId)}/ask`, { body: { question: q } });
    state.chat.push(item);
  } catch (err) { toast(err.message, 'bad'); }
  finally { $('#chat-send').classList.remove('loading'); $('#chat-send').disabled = !aiOn(); }
  renderChat();
};
$('#chat-clear').onclick = async () => {
  if (!confirm('이 녹화의 질문·답변 기록을 지울까요?')) return;
  await api(`/api/manuals/${encodeURIComponent(state.recId)}/chat/clear`, { body: {} }).catch(() => {});
  state.chat = []; renderChat();
};

// ---- 말로 고치기
const FIELD_NAME = { value: '값', description: '설명', target: '대상 이름', 'excel.header': '열', 'excel.formula': '수식',
  'excel.cond.values': '조건 값', 'excel.scope.header': '채울 행 조건 열', 'excel.scope.values': '채울 행 조건 값' };
$('#edit-run').onclick = async () => {
  const request = $('#edit-req').value.trim();
  if (!request) { toast('무엇을 바꿀지 적어 주세요', 'bad'); $('#edit-req').focus(); return; }
  const values = {};
  $$('#edit-vars [data-evar]').forEach((i) => { if (i.value) values[i.dataset.evar] = i.value; });
  $('#edit-result').innerHTML = '';
  const job = await runJob({ kind: 'edit', rid: state.recId, request, values }, 'edit', [$('#edit-run')], '변경안 만들기');
  if (job.result) renderProposal(job.result);
};

function renderProposal(p) {
  const box = $('#edit-result');
  if (p.feasible === 'needs_recording') {
    box.innerHTML = `<div class="banner warn">🎬 이 변경은 녹화가 필요합니다<small>${esc(p.reason || p.summary)}</small></div>
      ${p.alternative ? `<div class="alt"><b>대안</b><div>${esc(p.alternative).replace(/\n/g, '<br>')}</div></div>` : ''}
      <div class="alt"><b>추천 방법</b><div>바뀐 부분(예: B 사이트에서 받아오기)만 <b>새로 녹화</b>해 매크로로 만들고,
        그대로 쓰는 부분(예: Excel 정리)과 <b>🔗 업무 연결</b>로 이어 붙이면 전체를 다시 녹화하지 않아도 됩니다.</div></div>
      <div class="actions"><button class="primary" id="alt-rec">🎬 바뀐 부분만 녹화하러 가기</button>
        <button id="alt-chain">🔗 업무 연결 만들러 가기</button></div>`;
    $('#alt-rec').onclick = () => { showTab('record'); setRecMode('site'); $('#rec-name').value = `${state.detail?.name || ''}_바뀐부분`; $('#rec-name').focus(); };
    $('#alt-chain').onclick = () => { showTab('run'); setTimeout(() => { $('#chain-card').scrollIntoView({ behavior: 'smooth' }); $('#chain-new').click(); }, 600); };
    return;
  }
  if (p.feasible !== 'yes') {
    box.innerHTML = `<div class="banner warn">🤔 요청을 조금 더 구체적으로 적어 주세요<small>${esc(p.reason || p.summary)}</small></div>`;
    return;
  }
  const mc = p.macro_changes.map((c) => `<tr><td>${c.step}</td><td>${esc(FIELD_NAME[c.field] || c.field)}</td>
    <td class="before">${esc(c.before)}</td><td class="after">${esc(c.after)}</td></tr>`).join('');
  const wc = p.web_changes.map((c) => `<tr><td>${c.step}</td><td>${c.adapted ? tag('이어서 맞춤', 'blue') : '화면 항목'}</td>
    <td class="before">${esc(c.before.target)} (${esc(c.before.action)})</td>
    <td class="after">${esc(c.after.target)} (${esc(c.after.action)})<small>찾은 항목: ${esc(c.element.tag)}${c.element.id ? '#' + esc(c.element.id) : ''}</small></td></tr>`).join('');
  const man = p.manual_changes.map((c) => `<div class="mdiff"><div class="before">${esc(c.before).replace(/\n/g, '<br>')}</div>
    <div class="arrow">→</div><div class="after">${esc(c.after).replace(/\n/g, '<br>')}</div></div>`).join('');
  const t = p.test || {};
  box.innerHTML = `
    <div class="banner ${p.applicable ? 'ok' : 'bad'}">${p.applicable ? '✅ 변경안이 준비됐습니다' : '⛔ 이대로는 적용할 수 없습니다'}
      <small>${esc(p.summary)}</small></div>
    ${p.refresh ? `<p class="hint">🔄 사이트를 다시 돌며 지금 화면 ${p.screens_read || 0}개를 읽었습니다${(p.live_shots || []).length ? ` · 단계 사진 ${p.live_shots.length}장 새로 찍음` : ''}</p>` : ''}
    ${p.problems.length ? `<ul class="review-list">${p.problems.map((x) => `<li>${tag('문제', 'bad')} ${esc(x)}</li>`).join('')}</ul>` : ''}
    ${p.warnings.length ? `<ul class="review-list">${p.warnings.map((x) => `<li>${tag('확인', 'warn')} ${esc(x)}</li>`).join('')}</ul>` : ''}
    ${mc || wc ? `<h3>매크로 변경</h3><div class="table-wrap"><table class="diff"><thead><tr><th>단계</th><th>항목</th><th>지금</th><th>바뀐 뒤</th></tr></thead>
      <tbody>${mc}${wc}</tbody></table></div>` : ''}
    ${man ? `<h3>매뉴얼 변경</h3>${man}` : ''}
    <h3>시험 실행</h3><p class="test-line ${t.success ? 'ok' : 'bad'}">${t.ran ? (t.success ? '✅ ' : '⛔ ') : 'ℹ '}${esc(t.message || '')}</p>
    <div class="actions">
      <button class="primary" id="edit-apply" ${p.applicable ? '' : 'disabled'}>✅ 적용</button>
      <button class="ghost" id="edit-discard">버리기</button>
      <span class="hint">적용하면 매크로와 매뉴얼이 바뀌고, 지금 내용은 이전 버전으로 보관됩니다</span>
    </div>`;
  $('#edit-discard').onclick = () => { box.innerHTML = ''; };
  $('#edit-apply').onclick = async () => {
    try {
      await api(`/api/edits/${encodeURIComponent(p.rid)}/${p.id}/apply`, { body: {} });
      toast('변경안을 적용했습니다', 'ok');
      confetti();
      $('#edit-req').value = '';
      await loadDetail();
      $('#manual-area').scrollIntoView({ behavior: 'smooth' });
    } catch (e) { toast(e.message, 'bad'); }
  };
  box.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

$('#manual-undo').onclick = () => { if (confirm('가장 최근에 보관한 이전 버전으로 되돌릴까요?')) undoManual(); };

async function saveAnswers(quiet) {
  const answers = {};
  $$('#qa-form textarea').forEach((t) => (answers[t.name] = t.value));
  await api(`/api/recordings/${encodeURIComponent(state.recId)}/answers`, { body: { answers } });
  $('#qa-saved').textContent = '저장했습니다. "② 매뉴얼 생성"을 누르면 답변이 반영됩니다.';
  if (!quiet) toast('답변을 저장했습니다', 'ok');
}

$('#btn-save-answers').onclick = () => saveAnswers().catch((e) => toast(e.message, 'bad'));
$('#btn-questions').onclick = async () => {
  const job = await runJob({ kind: 'questions', rid: state.recId, use_ai: useAI() }, 'man', [$('#btn-questions'), $('#btn-manual')], '질문 생성');
  if (job.status === 'done') loadDetail();
};
$('#btn-manual').onclick = async () => {
  if (state.manual?.edited && !confirm('직접 고친 매뉴얼이 있습니다.\n다시 생성하면 새 내용으로 바뀝니다. (지금 내용은 "↶ 이전 버전"으로 되돌릴 수 있게 보관됩니다)\n계속할까요?')) return;
  if ($$('#qa-form textarea').length) await saveAnswers(true).catch(() => {});   // 적어 둔 답변은 먼저 저장
  // 이번 매뉴얼에만 AI에게 줄 요청 (다시 만들 때도 그대로 쓰임)
  try { await api(`/api/recordings/${encodeURIComponent(state.recId)}/brief`, { method: 'PUT', body: { text: $('#man-brief').value } }); } catch (e) {}
  const job = await runJob({ kind: 'manual', rid: state.recId, use_ai: useAI() }, 'man', [$('#btn-manual'), $('#btn-questions')], '매뉴얼 생성');
  if (job.status === 'done') { await loadManual(); $('#manual-area').scrollIntoView({ behavior: 'smooth' }); }
};

// ---------------- 📚 매뉴얼 배경지식: 매뉴얼을 만들기 전에 AI에게 미리 알려 줄 내용 (용어·문체·예시·내 섹션)
async function loadBrief() {
  const box = $('#man-brief-box');
  if (!state.recId) { box.hidden = true; return; }
  box.hidden = false;
  try { $('#man-brief').value = (await api(`/api/recordings/${encodeURIComponent(state.recId)}/brief`)).text || ''; } catch (e) { $('#man-brief').value = ''; }
  $('#man-brief-box').open = !!$('#man-brief').value;
  try {
    const g = state.guide = await api('/api/manual-guide');
    const on = g.enabled && (g.background || g.rules || g.example || g.reader || g.tone || g.detail || g.sections.length || g.files.length);
    $('#guide-state').textContent = on ? '📚 배경지식 사용 중' : '배경지식 없음';
    $('#guide-state').className = `chip ${on ? 'ok' : ''}`;
  } catch (e) {}
}
async function openGuide() {
  let g;
  try { g = state.guide = await api('/api/manual-guide'); } catch (e) { toast(e.message, 'bad'); return; }
  const opt = (k) => `<option value="">(정하지 않음)</option>` + g.options[k].map((o) => `<option ${o === g[k] ? 'selected' : ''}>${esc(o)}</option>`).join('');
  const secRow = (s = {}) => `<div class="gd-sec"><input data-s="name" maxlength="30" value="${esc(s.name || '')}" placeholder="섹션 이름 (예: 관련 규정)">
    <input data-s="hint" maxlength="200" value="${esc(s.hint || '')}" placeholder="무엇을 적을지 (예: 업무에 해당하는 사내 규정 조항)"><button type="button" class="me-b danger" data-sdel>🗑</button></div>`;
  openStaffModal('📚 매뉴얼 배경지식 — AI에게 미리 알려 주기', `
    <label class="check"><input type="checkbox" id="gd-on" ${g.enabled ? 'checked' : ''}> 배경지식 사용</label>
    <label>회사·업무 배경
      <textarea id="gd-bg" rows="4" maxlength="4000" placeholder="예: 우리 팀은 위탁업체 점검을 담당한다. '점검현황'은 그룹웨어 > 업무 > 위탁관리 메뉴. 금액은 천 원 단위로 쓴다.">${esc(g.background)}</textarea></label>
    <div class="form-grid gd-style">
      <label>읽는 사람<select id="gd-reader">${opt('reader')}</select></label>
      <label>문체<select id="gd-tone">${opt('tone')}</select></label>
      <label>자세한 정도<select id="gd-detail">${opt('detail')}</select></label>
    </div>
    <label>작성 규칙
      <textarea id="gd-rules" rows="2" maxlength="1500" placeholder="예: 단계 설명은 '메뉴 > 버튼' 형식으로. 개인정보가 나오는 단계에는 '화면 공유 금지'를 붙인다.">${esc(g.rules)}</textarea></label>
    <label>원하는 매뉴얼 예시
      <textarea id="gd-ex" rows="4" maxlength="5000" placeholder="잘 쓴 기존 매뉴얼을 붙여 넣으세요">${esc(g.example)}</textarea></label>
    <div class="vlabel">내 섹션</div>
    <div id="gd-secs">${g.sections.map(secRow).join('')}</div>
    <button type="button" class="ghost sm" id="gd-sec-add">＋ 섹션 추가</button>
    <div class="vlabel">참고 파일</div>
    <div id="gd-files">${g.files.map((f) => `<span class="chip">${esc(f)} <a href="#" data-fdel="${esc(f)}" title="빼기">✕</a></span>`).join('') || '<span class="hint">없음</span>'}</div>
    <input type="file" id="gd-file" multiple accept=".txt,.md,.csv,.xlsx,.xlsm,.docx,.pdf">
    <details class="tk-draft"><summary>AI에게 실제로 전달되는 글 보기</summary><pre class="log" id="gd-preview">불러오는 중…</pre></details>
    <p class="hint">⚠ 외부 AI에 연결되어 있으면 이 내용도 전송됩니다.</p>
    <div class="actions"><button class="ghost" id="gd-cancel">닫기</button><span class="spacer"></span><button class="primary" id="gd-save">저장</button></div>`);
  const bindSec = () => $$('#gd-secs [data-sdel]').forEach((b) => (b.onclick = () => b.closest('.gd-sec').remove()));
  bindSec();
  $('#gd-sec-add').onclick = () => { if ($$('#gd-secs .gd-sec').length >= 8) return toast('섹션은 8개까지입니다', 'bad'); $('#gd-secs').insertAdjacentHTML('beforeend', secRow()); bindSec(); };
  const collect = () => ({ enabled: $('#gd-on').checked, background: $('#gd-bg').value, reader: $('#gd-reader').value, tone: $('#gd-tone').value,
    detail: $('#gd-detail').value, rules: $('#gd-rules').value, example: $('#gd-ex').value,
    sections: $$('#gd-secs .gd-sec').map((r) => ({ name: $('[data-s="name"]', r).value, hint: $('[data-s="hint"]', r).value })).filter((s) => s.name.trim()) });
  const preview = async () => { try { $('#gd-preview').textContent = (await api(`/api/manual-guide/preview?rid=${encodeURIComponent(state.recId || '')}`)).text; } catch (e) {} };
  preview();
  const save = async (quiet) => { await api('/api/manual-guide', { method: 'PUT', body: collect() }); if (!quiet) toast('배경지식을 저장했습니다. 다음 매뉴얼 생성부터 쓰입니다', 'ok'); loadBrief(); };
  $('#gd-file').onchange = async (e) => {
    await save(true).catch(() => {});
    const fd = new FormData();
    [...e.target.files].slice(0, 10).forEach((f) => fd.append('files', f, f.name));
    try { const r = await fetch('/api/manual-guide/files', { method: 'POST', body: fd }); if (!r.ok) throw new Error('파일을 올리지 못했습니다'); openGuide(); }
    catch (err) { toast(err.message, 'bad'); }
  };
  $$('#gd-files [data-fdel]').forEach((a) => (a.onclick = async (e) => {
    e.preventDefault(); await save(true).catch(() => {});
    await api(`/api/manual-guide/files/${encodeURIComponent(a.dataset.fdel)}`, { method: 'DELETE' }); openGuide();
  }));
  $('#gd-cancel').onclick = closeStaffModal;
  $('#gd-save').onclick = async () => { try { await save(); preview(); closeStaffModal(); } catch (e) { toast(e.message, 'bad'); } };
}
$('#guide-open').onclick = openGuide;

// ================================================================ ④ 매크로 실행

async function loadMacros() {
  const list = state.macros = await api('/api/macros');
  loadChains();
  const visible = list.filter((m) => !m.is_eval);   // 평가 스크립트가 만든 eval_* 매크로는 목록에서 뺀다
  const sel = $('#macro-select');
  const prev = sel.value;
  sel.innerHTML = visible.map((m) =>
    `<option value="${esc(m.id)}">${KIND_ICON[m.kind] || '🌐'} ${esc(m.name || m.id)} · 단계 ${m.steps} · 변수 ${m.variables}</option>`).join('');
  if (visible.find((m) => m.id === prev)) sel.value = prev;
  $('#macro-empty').hidden = visible.length > 0;
  $('#macro-area').hidden = !visible.length;
  if (visible.length) loadMacro();
}

async function loadMacro() {
  const m = state.macro = await api(`/api/macros/${encodeURIComponent($('#macro-select').value)}`);
  const hasFile = m.variables.some((v) => v.type === 'file');
  if (hasFile) await loadMacroFiles(m.id);
  $('#var-form').innerHTML = m.variables.map((v) => v.type === 'file' ? `
    <div class="vlabel span-all">${esc(v.name)} <small>이번에 처리할 파일 — 녹화 때와 <b>같은 양식</b>의 다른 파일(예: 다음 달 파일)을 고르면 같은 작업을 해 줍니다</small>
      <span class="var-file"><select data-var="${esc(v.name)}" data-default="${esc(v.default ?? '')}" aria-label="${esc(v.name)}"></select>
        <label class="button">⬆ 내 PC 파일 올리기<input type="file" data-upload="${esc(v.name)}" accept=".xlsx,.xlsm,.xls,.csv" hidden></label></span>
      <small class="file-match" data-match-for="${esc(v.name)}"></small>
    </div>` : `
    <label>${esc(v.name)} <small>${esc(v.description || '')} · ${esc(v.default_rule)}</small>
      <input data-var="${esc(v.name)}" type="${v.secret ? 'password' : 'text'}"
        value="${v.secret ? '' : esc(v.default ?? '')}" placeholder="${v.secret ? '실행할 때마다 입력' : ''}">
    </label>`).join('') || '<p class="hint">변수가 없는 매크로입니다.</p>';
  $$('#var-form select[data-var]').forEach((s) => fillMacroFileSelect(s, s.dataset.default, s.dataset.default));
  $$('#var-form [data-upload]').forEach((inp) => (inp.onchange = async () => {
    const path = await uploadExcel(inp);
    const sel = $(`#var-form select[data-var="${CSS.escape(inp.dataset.upload)}"]`);
    if (path) { await loadMacroFiles(state.macro.id); fillMacroFileSelect(sel, path, sel.dataset.default); renderMacroSteps(); }
  }));
  $$('#var-form [data-var]').forEach((i) => (i.oninput = i.onchange = renderMacroSteps));
  const changes = m.steps.some((s) => s.changes_data);
  const win = m.kind === 'window';   // 창 녹화 매크로: 실제 화면에서만 실행 (숨김 실행 없음)
  $('#opt-headless').closest('label').hidden = win;
  if (win) $('#opt-headless').checked = false;
  $('#opt-allow').disabled = !changes;
  $('#change-warn').hidden = !changes || $('#opt-allow').checked;
  $('#run-result').hidden = true;
  $('#run-job').hidden = true;
  renderMacroSteps(true);
}

// ---------------- 엑셀 매크로의 입력 파일: 녹화 때와 같은 양식인지 표시
async function loadMacroFiles(mid) {
  try { state.macroFiles = await api(`/api/macros/${encodeURIComponent(mid)}/files`); } catch (e) { state.macroFiles = []; }
}

const MATCH_GROUP = { true: '✓ 녹화 때와 같은 양식 (실행 가능)', null: '양식 확인 못 함', false: '✗ 다른 양식 (실행하면 첫 단계에서 멈춤)' };

function fillMacroFileSelect(sel, selected, extra = '', extraLabel = '(녹화 때 파일)') {
  const files = state.macroFiles || [];
  const groups = {};
  files.forEach((f) => (groups[String(f.match)] ||= []).push(f));
  let html = ['true', 'null', 'false'].filter((k) => groups[k]).map((k) =>
    `<optgroup label="${esc(MATCH_GROUP[k])}">${groups[k].map((f) =>
      `<option value="${esc(f.path)}" data-match="${k}">${esc(f.name)}${f.group === '올린 파일' ? ' (올린 파일)' : ''}</option>`).join('')}</optgroup>`).join('');
  if (extra && !files.some((f) => f.path === extra)) {
    html = `<option value="${esc(extra)}" data-match="null">${esc(extra.split('/').pop())} ${esc(extraLabel)}</option>` + html;
  }
  sel.innerHTML = html || '<option value="">엑셀 파일이 없습니다 — ⬆ 버튼으로 올리세요</option>';
  if ([...sel.options].some((o) => o.value === selected)) sel.value = selected;
  const note = () => {
    const box = $(`[data-match-for="${CSS.escape(sel.dataset.var)}"]`);
    const k = sel.selectedOptions[0]?.dataset.match;
    if (!box) return;
    box.className = `file-match ${k === 'true' ? 'ok' : k === 'false' ? 'bad' : ''}`;
    box.textContent = k === 'true' ? '✓ 녹화 때 파일과 머리글이 같습니다'
      : k === 'false' ? '✗ 머리글(열 이름)이 녹화 때와 다릅니다. 실행하면 첫 단계에서 멈춥니다' : '';
  };
  sel.addEventListener('change', note);
  note();
}

function varValues() {
  const values = {};
  $$('#var-form [data-var]').forEach((i) => (values[i.dataset.var] = i.value));
  return values;
}

function renderMacroSteps(animate) {
  const values = varValues();
  const secret = new Set(state.macro.variables.filter((v) => v.secret).map((v) => v.name));
  const fill = (s) => (s || '').replace(/\{\{(.+?)\}\}/g, (_, n) => (secret.has(n) ? '***' : values[n] ?? ''));
  const tbody = $('#macro-steps tbody');
  tbody.innerHTML = state.macro.steps.map((s) => `
    <tr class="${s.skip ? 'not-run' : ''}"><td>${s.step}</td><td>${tag(s.action, 'blue')}</td><td>${esc(s.description)}</td>
    <td><b>${['입력', '선택', '이동', '대기'].includes(s.action) || s.excel ? esc(fill(s.value)) : ''}</b></td>
    <td>${s.changes_data ? tag('데이터 변경', 'warn') : ''}${s.skip ? tag('건너뜀', '') : ''}${s.wait_after ? tag(`뒤에 ${s.wait_after}초`, '') : ''}${s.added ? tag('직접 추가', 'blue') : ''}</td></tr>`).join('');
  $('#macro-undo').hidden = !state.macro.history;
  $('#macro-undo').title = `고치기 전 매크로 ${state.macro.history || 0}개 보관됨`;
  $('#macro-edited').textContent = state.macro.edited_at ? `✏️ ${state.macro.edited_at.replace('T', ' ').slice(0, 16)} 직접 고침${state.macro.edit_note ? ` — ${state.macro.edit_note}` : ''}` : '';
  if (animate === true) animateRows(tbody);
}

$('#macro-select').onchange = () => { closeMacroEditor(); loadMacro(); };

// ---------------- ✏️ 매크로 고치기 (AI 없이 직접)
const ME_VALUE_ACTIONS = ['입력', '선택', '이동', '대기'];
const isLocked = (s) => ['open', 'save'].includes(s.excel?.op);   // 엑셀 파일 열기·저장은 고정
function closeMacroEditor() {
  $('#macro-editor').hidden = true; $('#macro-steps-wrap').hidden = false; $('#macro-edit').disabled = false;
}
function openMacroEditor() {
  const m = state.macro;
  const win = m.kind === 'window';
  state.medit = {
    excel: m.kind === 'excel', win,
    steps: m.steps.map((s) => ({ orig: s.step, action: s.action, target: s.target, description: s.description, value: s.value ?? '',
      skip: !!s.skip, wait_after: s.wait_after || 0, changes_data: !!s.changes_data,
      locator: win ? { text: s.window?.element?.name || '', id: s.window?.element?.automation_id || '' } : { ...(s.locator || {}) },
      locked: isLocked(s) || (win && s.action === '창 열기'), added: !!s.added })),
    vars: m.variables.map((v) => ({ orig_name: v.name, name: v.name, description: v.description || '', default_rule: v.default_rule,
      recorded_value: v.recorded_value, type: v.type || '', secret: v.secret })),
  };
  $('#macro-steps-wrap').hidden = true; $('#macro-editor').hidden = false; $('#macro-edit').disabled = true;
  renderMacroEditor();
}
function readMacroEditor() {   // 화면에 적은 값을 state.medit로
  const ed = state.medit;
  $$('#macro-editor tr[data-i]').forEach((tr) => {
    const s = ed.steps[+tr.dataset.i];
    $$('[data-k]', tr).forEach((el) => { s[el.dataset.k] = el.type === 'checkbox' ? el.checked : el.value; });
    const adv = $(`#macro-editor tr[data-adv="${tr.dataset.i}"]`);
    if (adv) {
      $$('[data-loc]', adv).forEach((el) => (s.locator[el.dataset.loc] = el.value));
      const cd = $('[data-k="changes_data"]', adv);
      if (cd) s.changes_data = cd.checked;
    }
  });
  $$('#macro-editor tr[data-v]').forEach((tr) => {
    const v = ed.vars[+tr.dataset.v];
    $$('[data-vk]', tr).forEach((el) => (v[el.dataset.vk] = el.value));
  });
}
function renderMacroEditor() {
  const ed = state.medit;
  const rows = ed.steps.map((s, i) => {
    const valueEditable = !ed.excel && ME_VALUE_ACTIONS.includes(s.action);
    const hasVar = /\{\{.+?\}\}/.test(s.value);
    return `<tr data-i="${i}" class="${s.skip ? 'me-skip' : ''}">
      <td class="me-move">${s.locked ? '' : `<button type="button" class="me-b" data-up ${i === 0 ? 'disabled' : ''} title="위로">↑</button><button type="button" class="me-b" data-down ${i === ed.steps.length - 1 ? 'disabled' : ''} title="아래로">↓</button>`}</td>
      <td>${i + 1}</td><td>${tag(s.action, s.added || s.orig == null ? 'blue' : '')}</td>
      <td><input data-k="description" value="${esc(s.description || '')}" aria-label="설명"></td>
      <td>${valueEditable ? `<input data-k="value" value="${esc(s.value)}" aria-label="값" ${s.locator?.input_type === 'password' ? 'placeholder="(비밀번호)"' : ''}>${hasVar ? '<small class="me-var">변수 — 실행 때 위 변수 값으로 바뀜</small>' : ''}`
        : `<span class="me-ro">${esc(s.value || '')}</span>`}</td>
      <td class="c"><input type="checkbox" data-k="skip" ${s.skip ? 'checked' : ''} ${s.locked ? 'disabled' : ''} aria-label="건너뛰기"></td>
      <td>${ed.excel ? '' : `<input type="number" min="0" max="60" step="0.5" data-k="wait_after" value="${s.wait_after || ''}" placeholder="0" aria-label="뒤에 기다리기(초)">`}</td>
      <td class="me-act">${!ed.excel && s.orig != null ? `<button type="button" class="me-b" data-adv-btn title="이 단계의 대상을 찾는 방법">찾는 방법</button>` : ''}
        ${s.locked ? '<small class="hint">고정</small>' : '<button type="button" class="me-b danger" data-del title="이 단계 지우기">🗑</button>'}</td></tr>
      ${!ed.excel && s.orig != null ? `<tr class="me-adv" data-adv="${i}" hidden><td></td><td colspan="7">
        <div class="me-adv-grid">
          <label>${ed.win ? '대상 이름 <small>버튼·메뉴·칸의 이름 (화면에 보이는 글자)</small>' : '보이는 글자 <small>버튼·메뉴에 적힌 글자 (가장 쉬움)</small>'}<input data-loc="text" value="${esc(s.locator.text || '')}"></label>
          <label>${ed.win ? '자동화 id <small>(고급) 프로그램이 붙인 번호</small>' : 'id <small>화면 요소 번호</small>'}<input data-loc="id" value="${esc(s.locator.id || '')}"></label>
          ${ed.win ? '' : `<label class="wide">선택자 <small>(고급) CSS 경로</small><input data-loc="selector" value="${esc(s.locator.selector || '')}"></label>`}
          ${s.locator.frame ? `<p class="hint">이 단계는 프레임 <b>${esc(s.locator.frame)}</b> 안에 있습니다 (실행할 때 그 안에서 먼저 찾음)</p>` : ''}
          <label class="opt-inline"><input type="checkbox" data-k="changes_data" ${s.changes_data ? 'checked' : ''}> 데이터를 바꾸는 단계 (실행 전 확인)</label>
        </div></td></tr>` : ''}`;
  }).join('');
  const vars = ed.vars.map((v, i) => `<tr data-v="${i}">
    <td><input data-vk="name" value="${esc(v.name)}" aria-label="변수 이름"></td>
    <td><input data-vk="description" value="${esc(v.description)}" aria-label="설명"></td>
    <td>${v.type === 'file' || v.type === 'login' ? `<span class="me-ro">${v.type === 'file' ? '실행할 때 파일 고르기' : '저장된 로그인 정보'}</span>`
      : `<input data-vk="default_rule" list="me-rules" value="${esc(v.default_rule)}" aria-label="기본값 규칙">`}</td>
    <td>${v.type ? '' : `<input data-vk="recorded_value" value="${v.secret ? '' : esc(v.recorded_value)}" ${v.secret ? 'disabled placeholder="(비밀번호)"' : ''} aria-label="녹화값">`}</td></tr>`).join('');
  $('#macro-editor').innerHTML = `
    ${ed.excel ? '<p class="hint">엑셀 매크로는 설명·순서·건너뛰기·지우기만 고칠 수 있습니다.</p>' : ''}
    <div class="table-wrap"><table class="me-table"><thead><tr><th></th><th>#</th><th>동작</th><th>설명</th><th>값</th><th>건너뛰기</th>${ed.excel ? '<th></th>' : '<th>뒤에 기다리기(초)</th>'}<th></th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    ${ed.excel ? '' : `<div class="me-add"><b>＋ 단계 추가</b>
      <select id="ma-action" aria-label="추가할 동작">${ed.win ? '<option value="대기">대기 — 몇 초 기다리기</option>'
        : `<option value="클릭">클릭 — 버튼·메뉴 누르기</option><option value="입력">입력 — 칸에 값 넣기</option>
        <option value="대기">대기 — 몇 초 기다리기</option><option value="이동">이동 — 주소 열기</option>`}</select>
      <input id="ma-a" aria-label="대상"><input id="ma-b" aria-label="값">
      <button type="button" class="sm" id="ma-go">맨 끝에 추가</button></div>`}
    ${ed.vars.length ? `<h3 class="me-h3">변수 (실행할 때마다 바뀌는 값)</h3><div class="table-wrap"><table class="me-table me-vars"><thead><tr><th>이름</th><th>설명</th><th>기본값 규칙</th><th>녹화값</th></tr></thead><tbody>${vars}</tbody></table></div>
      <datalist id="me-rules">${(state.macro.rule_options || []).map((r) => `<option value="${esc(r)}">`).join('')}</datalist>` : ''}
    <label class="me-note">무엇을 고쳤나요? <small>(선택)</small><input id="me-note" maxlength="200" placeholder="예: 조회 버튼 찾는 글자 수정, 3단계 뒤 2초 대기"></label>
    <div class="actions"><button type="button" class="ghost" id="me-cancel">취소</button><button type="button" class="primary" id="me-save">저장</button></div>`;
  const setAdd = () => {
    const a = $('#ma-action')?.value;
    if (!a) return;
    const ph = { 클릭: ['누를 버튼·메뉴에 보이는 글자 (예: 조회)', ''], 입력: ['입력 칸 이름 (예: 기준일자)', '넣을 값'],
      대기: ['', '기다릴 초 (예: 2)'], 이동: ['', 'https://…'] }[a];
    $('#ma-a').placeholder = ph[0]; $('#ma-a').hidden = !ph[0]; $('#ma-b').placeholder = ph[1]; $('#ma-b').hidden = !ph[1];
  };
  if ($('#ma-action')) { $('#ma-action').onchange = setAdd; setAdd(); }
  $('#ma-go') && ($('#ma-go').onclick = () => {
    readMacroEditor();
    const a = $('#ma-action').value, x = $('#ma-a').value.trim(), y = $('#ma-b').value.trim();
    if ((a === '클릭' || a === '입력') && !x) { toast('대상을 입력하세요', 'bad'); return; }
    if ((a === '대기' || a === '이동') && !y) { toast('값을 입력하세요', 'bad'); return; }
    state.medit.steps.push({ orig: null, action: a, text: a === '클릭' ? x : '', label: a === '입력' ? x : '', value: a === '클릭' ? '' : y,
      description: { 클릭: `'${x}'을(를) 클릭한다`, 입력: `'${x}'에 값을 입력한다`, 대기: `${y}초 기다린다`, 이동: '지정한 주소로 이동한다' }[a],
      skip: false, wait_after: 0, locator: {}, added: true });
    renderMacroEditor();
  });
  $$('#macro-editor tr[data-i]').forEach((tr) => {
    const i = +tr.dataset.i;
    const move = (d) => {
      readMacroEditor();
      const st = state.medit.steps, j = i + d;
      if (j < 0 || j >= st.length || st[j].locked) { toast('엑셀 파일 열기·저장 단계 자리로는 옮길 수 없습니다', 'bad'); return; }
      [st[i], st[j]] = [st[j], st[i]]; renderMacroEditor();
    };
    $('[data-up]', tr) && ($('[data-up]', tr).onclick = () => move(-1));
    $('[data-down]', tr) && ($('[data-down]', tr).onclick = () => move(1));
    $('[data-del]', tr) && ($('[data-del]', tr).onclick = () => { readMacroEditor(); state.medit.steps.splice(i, 1); renderMacroEditor(); });
    $('[data-adv-btn]', tr) && ($('[data-adv-btn]', tr).onclick = () => { const a = $(`#macro-editor tr[data-adv="${i}"]`); a.hidden = !a.hidden; });
  });
  $('#me-cancel').onclick = closeMacroEditor;
  $('#me-save').onclick = async () => {
    readMacroEditor();
    const ed = state.medit;
    const steps = ed.steps.map((s) => (s.orig == null
      ? { orig: null, action: s.action, text: s.text, label: s.label, value: s.value, description: s.description, wait_after: s.wait_after }
      : { orig: s.orig, description: s.description, value: s.value, skip: s.skip, wait_after: s.wait_after, changes_data: s.changes_data, locator: s.locator }));
    const variables = ed.vars.map((v) => ({ orig_name: v.orig_name, name: v.name, description: v.description, default_rule: v.default_rule,
      ...(v.secret || v.type ? {} : { recorded_value: v.recorded_value }) }));
    try {
      const r = await api(`/api/macros/${encodeURIComponent(state.macro.id)}`, { method: 'PUT', body: { steps, variables, note: $('#me-note').value } });
      toast(`매크로를 고쳤습니다 (단계 ${r.steps}개)${r.removed_vars.length ? ` · 더 쓰이지 않는 변수 뺌: ${r.removed_vars.join(', ')}` : ''}${r.manual_synced ? ' · 매뉴얼 처리 순서도 맞춤' : ''}`, 'ok');
      closeMacroEditor(); loadMacro();
    } catch (e) { toast(e.message, 'bad'); }
  };
}
$('#macro-edit').onclick = openMacroEditor;
$('#macro-undo').onclick = async () => {
  try { await api(`/api/macros/${encodeURIComponent(state.macro.id)}/undo`, { body: {} }); toast('이전 매크로로 되돌렸습니다', 'ok'); closeMacroEditor(); loadMacro(); }
  catch (e) { toast(e.message, 'bad'); }
};
$('#opt-allow').onchange = (e) => ($('#change-warn').hidden = e.target.checked || !state.macro.steps.some((s) => s.changes_data));

// ---------------- 실패한 단계에서 멈춰 결정 기다리기 (웹·창 매크로): 다시 시도 · 건너뛰고 계속 · 끝내기
function renderPaused(job, jid) {
  const box = $('#run-result');
  const p = job.paused;
  const key = p ? `${jid}:${p.step}:${p.cause}` : '';
  if (key === state.pausedKey) return;
  state.pausedKey = key;
  if (!p) { if (box.dataset.paused) { box.innerHTML = '<p class="hint">▶ 이어서 실행하는 중…</p>'; delete box.dataset.paused; } return; }
  const hidden = $('#opt-headless').checked;
  box.hidden = false; box.dataset.paused = '1';
  box.innerHTML = `<div class="stop-card paused">
    <div class="sc-head">⏸ <b>${p.step}단계</b>에서 멈춰 기다리는 중입니다
      <small>${hidden ? '창 숨김으로 실행 중이라 화면을 직접 고칠 수는 없습니다. 다시 시도하거나 건너뛸 수 있습니다.'
        : `${state.macro.kind === 'window' ? '프로그램' : '자동 실행 브라우저'} 창은 그대로 열려 있습니다. 그 화면에서 문제(팝업·로그인·화면 이동 등)를 직접 해결한 뒤 아래에서 고르세요.`}</small></div>
    <dl><dt>멈춘 작업</dt><dd>${p.step}. ${esc(p.description || p.target || '')}</dd>
      <dt>원인</dt><dd>${esc(p.cause || '')}</dd>
      ${p.hint ? `<dt>해결 방법</dt><dd class="sc-hint">💡 ${esc(p.hint)}</dd>` : ''}</dl>
    <div class="pause-actions">
      <button class="primary" type="button" data-dec="retry">↻ 같은 단계 다시 시도</button>
      <button type="button" data-dec="skip" title="이 단계는 사람이 직접 처리했다고 보고 다음 단계로">⏭ 이 단계 건너뛰고 계속</button>
      <button class="ghost" type="button" data-dec="stop">■ 끝내기</button>
      <small class="hint">30분 안에 고르지 않으면 끝납니다</small></div>
    ${p.screenshot ? `<p class="sc-shot-label">멈춘 순간의 화면</p><img class="fail-shot" src="/files/runs/${encodeURIComponent(p.run_dir)}/${encodeURIComponent(p.screenshot)}" alt="멈춘 화면">` : ''}
  </div>`;
  $$('[data-dec]', box).forEach((b) => (b.onclick = async () => {
    try {
      await api(`/api/jobs/${jid}/decide`, { body: { action: b.dataset.dec } });
      toast({ retry: '같은 단계를 다시 시도합니다', skip: '이 단계를 건너뛰고 계속합니다', stop: '실행을 끝냅니다' }[b.dataset.dec], 'info');
      $$('[data-dec]', box).forEach((x) => (x.disabled = true));
    } catch (e) { toast(e.message, 'bad'); }
  }));
  box.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

// 화면을 새로 고쳤거나 다시 열었을 때: 돌고 있는(특히 멈춰 결정을 기다리는) 매크로 실행을 다시 이어 받는다
async function reattachRun() {
  if (state.runWatching) return;
  let list = [];
  try { list = await api('/api/jobs-running'); } catch (e) { return; }
  const j = list.find((x) => x.paused) || list[0];
  if (!j) return;
  if (j.mid && [...$('#macro-select').options].some((o) => o.value === j.mid) && $('#macro-select').value !== j.mid) {
    $('#macro-select').value = j.mid; await loadMacro();
  }
  state.runWatching = true; state.pausedKey = '';
  toast('진행 중인 매크로 실행을 다시 이어 받았습니다', 'info');
  try {
    const job = await runJob(null, 'run', [$('#btn-run')], '매크로 실행', null, renderPaused, j.id);
    delete $('#run-result').dataset.paused;
    if (job.result) renderRunResult(job.result);
  } finally { state.runWatching = false; }
}

$('#btn-run').onclick = () => runMacro();
async function runMacro(extra = {}) {
  const values = varValues();
  const missing = Object.entries(values).filter(([, v]) => !v.trim()).map(([k]) => k);
  if (missing.length) { toast(`값을 입력하세요: ${missing.join(', ')}`, 'bad'); return; }
  $('#run-result').hidden = true;
  state.pausedKey = '';
  const xlMacro = state.macro.kind === 'excel';
  $('#run-msg').textContent = state.macro.kind === 'window'
    ? `'${state.macro.window_title || state.macro.app}' 창을 앞으로 가져와 자동으로 작업합니다. 끝날 때까지 마우스·키보드를 건드리지 마세요.`
    : $('#opt-headless').checked ? ''
      : xlMacro ? 'Excel 창이 열려 자동으로 작업합니다. 건드리지 말고 지켜보세요.' : '자동 실행용 브라우저 창이 열립니다. 건드리지 말고 지켜보세요.';
  if (extra.resume_from) $('#run-msg').textContent = `${extra.resume_from}단계부터 중단 파일로 이어서 실행합니다.`;
  state.runWatching = true;
  const job = await runJob({
    kind: 'run', mid: $('#macro-select').value, values,
    checks: $('#opt-checks').checked, allow_changes: $('#opt-allow').checked, headless: $('#opt-headless').checked, ...extra,
  }, 'run', [$('#btn-run')], '매크로 실행', null, renderPaused);
  state.runWatching = false;
  $('#run-msg').textContent = '';
  delete $('#run-result').dataset.paused;
  if (job.result) renderRunResult(job.result);
}

// 엑셀 매크로가 멈췄을 때: 그때까지 한 작업(_중단.xlsx)으로 멈춘 단계부터 이어서 실행
function addResumeButton(box, r, runName) {
  const part = (r.downloads || []).find((f) => /_중단\.xlsx$/.test(f));
  if (r.kind !== 'excel' || r.success || !r.stopped_at || !part) return;
  const div = document.createElement('div');
  div.className = 'resume-box';
  div.innerHTML = `<b>▶ 이어서 실행</b> <span class="hint">원인을 고친 뒤(파일 수정·✏️ 매크로 고치기 등) 누르면, 그때까지 한 작업(${esc(part)})으로 <b>${r.stopped_at}단계부터</b> 이어서 합니다.</span>
    <button class="primary sm" type="button">${r.stopped_at}단계부터 이어서 실행</button>`;
  $('button', div).onclick = () => runMacro({ resume_from: r.stopped_at, resume_file: `runs/${runName}/${part}` });
  box.querySelector('.stop-card')?.after(div);
}

// 멈춘 곳 카드: 몇 단계 · 무엇을 하던 중 · 원인 · 해결 방법 · 자세한 오류 (매크로 실행·AI 직원 결과에서 같이 씀)
function stopCard(r, runName) {
  const st = r.stop || { step: r.stopped_at, description: '', cause: r.stop_message || '', hint: '', detail: '' };
  const where = st.step ? `<b>${st.step}단계</b>에서 멈췄습니다` : '<b>실행을 시작하지 못했습니다</b>';
  const shot = st.screenshot || (r.steps || []).find((s) => s.screenshot)?.screenshot;
  return `<div class="stop-card">
    <div class="sc-head">⛔ ${where} <small>총 ${r.total}단계 중 ${r.succeeded}단계 완료${st.step ? ` · ${st.step + 1}단계부터는 실행하지 않음` : ''}</small></div>
    <dl>
      <dt>멈춘 작업</dt><dd>${st.step ? `${st.step}. ` : ''}${esc(st.description || st.target || '')}
        ${st.action && st.step ? `<small>(${esc(st.action)} · ${esc(st.target || '')}${st.value ? ` · 값 ${esc(st.value)}` : ''})</small>` : ''}</dd>
      <dt>원인</dt><dd>${esc(st.cause || '')}</dd>
      ${st.hint ? `<dt>해결 방법</dt><dd class="sc-hint">💡 ${esc(st.hint)}</dd>` : ''}
    </dl>
    ${st.detail ? `<details><summary>자세한 오류 (전산 담당자에게 보여 줄 내용)</summary><pre>${esc(st.detail)}</pre></details>` : ''}
    ${shot ? `<p class="sc-shot-label">멈춘 순간의 화면 <small>(누르면 크게)</small></p><a href="/files/runs/${encodeURIComponent(runName)}/${encodeURIComponent(shot)}" target="_blank" rel="noopener">
      <img class="fail-shot" src="/files/runs/${encodeURIComponent(runName)}/${encodeURIComponent(shot)}" alt="멈춘 화면"></a>` : ''}
  </div>`;
}

function renderRunResult(r) {
  const runName = r.run_dir.split(/[\\/]/).pop();
  const box = $('#run-result');
  box.hidden = false;
  // 실행하지 않은 단계도 표에 함께 (어디까지 했고 어디부터 안 했는지 한눈에)
  const done = new Set(r.steps.map((s) => s.step));
  const rest = (state.macro?.steps || []).filter((s) => !done.has(s.step) && !r.success && r.total === state.macro.steps.length);
  box.innerHTML = `
    ${r.success
      ? `<div class="banner ok">✅ 성공 — 총 ${r.total}단계 중 ${r.succeeded}단계 완료 (${esc(r.version || '')})</div>`
      : stopCard(r, runName)}
    ${r.downloads.length ? `<p><b>${r.kind === 'excel' ? '📊 결과 파일 (눌러서 받기)' : '다운로드한 파일'}:</b> ${r.downloads.map((f) =>
      `<a href="/files/runs/${encodeURIComponent(runName)}/${encodeURIComponent(f)}">${esc(f)}</a>`).join(', ')}</p>` : ''}
    ${r.messages.length ? `<p><b>화면 메시지:</b> ${r.messages.map(esc).join(' / ')}</p>` : ''}
    ${r.steps.length || rest.length ? `<div class="table-wrap"><table><thead><tr><th>#</th><th>결과</th><th>동작</th><th>대상</th><th>메시지</th></tr></thead><tbody>
    ${r.steps.map((s) => `<tr class="${s.status === '실패' ? 'fail-row' : ''}"><td>${s.step}</td><td>${tag(s.status, s.status === '실패' ? 'bad' : 'ok')}</td>
      <td>${esc(s.action)}</td><td>${esc(s.target)}</td><td>${esc(s.message)}</td></tr>`).join('')}
    ${rest.map((s) => `<tr class="not-run"><td>${s.step}</td><td>${tag('실행 안 함', '')}</td><td>${esc(s.action)}</td><td>${esc(s.target)}</td><td>${esc(s.description || '')}</td></tr>`).join('')}
    </tbody></table></div>` : ''}`;
  animateRows($('tbody', box));
  addResumeButton(box, r, runName);
  if (r.success && r.downloads.length) addNextActions(box, `runs/${runName}/${r.downloads[0]}`);
  box.scrollIntoView({ behavior: 'smooth' });
  if (r.success) confetti();
}

// ---------------- 실행 결과 파일로 이어서 하기: 다음 매크로 실행 / Excel 녹화
function addNextActions(box, filePath) {
  const fileName = filePath.split('/').pop();
  const targets = (state.macros || []).filter((m) => m.file_vars?.length && m.id !== $('#macro-select').value);
  const isExcelFile = /\.(xlsx|xlsm|xls|csv)$/i.test(fileName);
  const div = document.createElement('div');
  div.className = 'next-actions';
  div.innerHTML = `<b>🔗 이 결과(${esc(fileName)})로 이어서:</b>
    ${targets.length ? `<select id="next-macro" aria-label="다음 업무 매크로">${targets.map((m) =>
      `<option value="${esc(m.id)}">📊 ${esc(m.name || m.id)}</option>`).join('')}</select>
      <button class="sm" id="next-run">다음 업무 실행 준비</button>` : '<span class="hint">입력 파일을 받는 매크로(엑셀 매크로)가 아직 없습니다.</span>'}
    ${isExcelFile ? '<button class="sm ghost" id="next-record">📊 이 파일로 Excel 녹화</button>' : ''}`;
  box.appendChild(div);
  const runBtn = $('#next-run', div);
  if (runBtn) runBtn.onclick = () => prepareNextMacro($('#next-macro', div).value, filePath);
  const recBtn = $('#next-record', div);
  if (recBtn) recBtn.onclick = () => recordWithFile(filePath);
}

// 다음 매크로를 고르고, 그 입력 파일 칸에 앞 결과 파일을 넣어 둔다 (실행은 사용자가 확인 후)
async function prepareNextMacro(mid, filePath) {
  await loadMacros();
  $('#macro-select').value = mid;
  await loadMacro();
  const sel = $('#var-form select[data-var]');
  if (sel) { fillMacroFileSelect(sel, filePath, filePath, '(앞 업무 결과)'); renderMacroSteps(); }
  $('#var-form').scrollIntoView({ behavior: 'smooth', block: 'center' });
  toast('입력 파일에 앞 업무 결과를 넣었습니다. 확인 후 ⚡ 실행을 누르세요', 'ok');
}

// 결과 파일로 Excel 녹화 시작 준비 (녹화 탭으로 이동, Excel 모드, 그 파일 선택)
async function recordWithFile(filePath) {
  showTab('record');
  setRecMode('excel');
  await loadExcelFiles();
  fillFileSelect($('#xl-file'), filePath, filePath, '(매크로 실행 결과)');
  checkXlWarn();
  $('#rec-name').focus();
  toast('녹화 이름을 입력하고 ● 녹화 시작을 누르세요', 'info');
}

// ================================================================ 🔗 업무 연결 (A 결과 → B 입력)

const macroById = (id) => (state.macros || []).find((m) => m.id === id);
const macroLabel = (m) => `${m?.kind === 'excel' ? '📊' : '🌐'} ${m?.name || m?.id || '(없는 매크로)'}`;

async function loadChains() {
  let list = [];
  try { list = state.chains = await api('/api/chains'); } catch (e) { state.chains = []; }
  $('#chain-list').innerHTML = list.map((c) => `
    <div class="chain-row">
      <b>${esc(c.name)}</b>
      <div class="chain-flow">${c.steps.map((s, i) => `${i ? '<span class="arrow">→ 결과 파일 →</span>' : ''}
        <span class="node ${s.kind === 'excel' ? 'excel' : ''}">${s.kind === 'excel' ? '📊' : '🌐'} ${esc(s.name)}</span>`).join('')}</div>
      ${c.problems.length ? `<span class="tag warn" title="${esc(c.problems.join(' / '))}">⚠ 설정 확인 필요</span>` : ''}
      <button class="sm" data-chain-run="${esc(c.id)}" ${c.problems.length ? 'disabled' : ''}>▶ 실행 준비</button>
      <button class="ghost sm" data-chain-del="${esc(c.id)}">삭제</button>
    </div>`).join('') || '<p class="hint">저장된 연결이 없습니다. <b>＋ 새 연결</b>로 "A 업무 결과 → B 업무" 흐름을 만들어 보세요.</p>';
  $$('[data-chain-run]').forEach((b) => (b.onclick = () => prepareChain(b.dataset.chainRun)));
  $$('[data-chain-del]').forEach((b) => (b.onclick = async () => {
    const c = state.chains.find((x) => x.id === b.dataset.chainDel);
    if (!confirm(`'${c.name}' 연결을 삭제할까요? (매크로는 지워지지 않습니다)`)) return;
    try { await api(`/api/chains/${encodeURIComponent(c.id)}/delete`, { body: {} }); toast('연결을 삭제했습니다', 'info'); } catch (e) { toast(e.message, 'bad'); }
    loadChains();
  }));
}

// ---- 연결 만들기
state.chainDraft = [];
function renderChainEditor() {
  const all = state.macros || [];
  const fileMacros = all.filter((m) => m.file_vars?.length);
  $('#chain-steps').innerHTML = state.chainDraft.map((s, i) => {
    const pool = i === 0 ? all : fileMacros;
    const m = macroById(s.macro);
    return `<div class="chain-step">
      <span class="no">${i + 1}</span>
      <label>${i === 0 ? '처음 업무' : `${i + 1}번째 업무 (앞 결과를 받음)`}
        <select data-step-macro="${i}">${pool.map((x) => `<option value="${esc(x.id)}" ${x.id === s.macro ? 'selected' : ''}>${esc(macroLabel(x))}</option>`).join('')
          || '<option value="">입력 파일을 받는 매크로가 없습니다</option>'}</select></label>
      <div class="link-col">${i === 0 ? '<p class="link-note">이 업무의 다운로드 파일·결과 파일이 다음 업무로 넘어갑니다</p>'
        : `<label>앞 결과를 넣을 칸<select data-step-link="${i}">${(m?.file_vars || []).map((v) => `<option ${v === s.link_var ? 'selected' : ''}>${esc(v)}</option>`).join('')}</select></label>`}</div>
      ${i >= 2 ? `<button class="ghost rm" data-step-rm="${i}" title="이 업무 빼기">✕</button>` : '<span></span>'}
    </div>`;
  }).join('');
  $$('[data-step-macro]').forEach((sel) => (sel.onchange = () => {
    const i = +sel.dataset.stepMacro;
    state.chainDraft[i].macro = sel.value;
    state.chainDraft[i].link_var = macroById(sel.value)?.file_vars?.[0] || '';
    renderChainEditor();
  }));
  $$('[data-step-link]').forEach((sel) => (sel.onchange = () => (state.chainDraft[+sel.dataset.stepLink].link_var = sel.value)));
  $$('[data-step-rm]').forEach((b) => (b.onclick = () => { state.chainDraft.splice(+b.dataset.stepRm, 1); renderChainEditor(); }));
}
function newDraftStep(i) {
  const pool = i === 0 ? (state.macros || []) : (state.macros || []).filter((m) => m.file_vars?.length);
  const m = pool.find((x) => !state.chainDraft.some((s) => s.macro === x.id)) || pool[0];
  return { macro: m?.id || '', link_var: i ? (m?.file_vars?.[0] || '') : undefined };
}
$('#chain-new').onclick = () => {
  if (!(state.macros || []).length) { toast('먼저 매크로를 만드세요', 'bad'); return; }
  state.chainDraft = [];
  state.chainDraft.push(newDraftStep(0));
  state.chainDraft.push(newDraftStep(1));
  $('#chain-name').value = '';
  $('#chain-editor').hidden = false;
  $('#chain-runner').hidden = true;
  renderChainEditor();
  $('#chain-name').focus();
};
$('#chain-add-step').onclick = () => { state.chainDraft.push(newDraftStep(state.chainDraft.length)); renderChainEditor(); };
$('#chain-cancel').onclick = () => ($('#chain-editor').hidden = true);
$('#chain-save').onclick = async () => {
  const name = $('#chain-name').value.trim();
  if (!name) { toast('연결 이름을 입력하세요', 'bad'); $('#chain-name').focus(); return; }
  try {
    await api('/api/chains', { body: { name, steps: state.chainDraft } });
    $('#chain-editor').hidden = true;
    toast('업무 연결을 저장했습니다', 'ok');
    loadChains();
  } catch (e) { toast(e.message, 'bad'); }
};

// ---- 연결 실행
async function prepareChain(cid) {
  const c = state.chains.find((x) => x.id === cid);
  state.chainRun = { chain: c, macros: [] };
  $('#chain-editor').hidden = true;
  $('#chain-runner').hidden = false;
  $('#chain-result').innerHTML = '';
  $('#chain-job').hidden = true;
  $('#chain-run-title').textContent = `🔗 ${c.name}`;
  await loadExcelFiles();
  const forms = [];
  for (const [i, s] of c.steps.entries()) {
    const m = await api(`/api/macros/${encodeURIComponent(s.macro)}`);
    state.chainRun.macros.push(m);
    const fields = m.variables.map((v) => {
      if (i > 0 && v.name === s.link_var) {
        return `<div class="vlabel">${esc(v.name)}<span class="linked">🔗 ${i}번째 업무의 결과 파일이 자동으로 들어갑니다</span></div>`;
      }
      if (v.type === 'file') {
        return `<div class="vlabel">${esc(v.name)} <small>${esc(v.description || '')}</small>
          <select data-cvar="${i}" data-name="${esc(v.name)}" data-default="${esc(v.default ?? '')}" aria-label="${esc(v.name)}"></select></div>`;
      }
      return `<label>${esc(v.name)} <small>${esc(v.description || '')}</small>
        <input data-cvar="${i}" data-name="${esc(v.name)}" type="${v.secret ? 'password' : 'text'}"
          value="${v.secret ? '' : esc(v.default ?? '')}" placeholder="${v.secret ? '실행할 때마다 입력' : ''}"></label>`;
    }).join('') || '<p class="hint">변수가 없는 매크로입니다.</p>';
    forms.push(`<fieldset><legend>${i + 1}. ${esc(macroLabel(m))}</legend><div class="var-grid">${fields}</div></fieldset>`);
  }
  $('#chain-run-forms').innerHTML = forms.join('');
  $$('#chain-run-forms select[data-cvar]').forEach((sel) => fillFileSelect(sel, sel.dataset.default, sel.dataset.default));
  const changes = state.chainRun.macros.some((m) => m.steps.some((s) => s.changes_data));
  $('#chain-opt-allow').disabled = !changes;
  $('#chain-runner').scrollIntoView({ behavior: 'smooth', block: 'start' });
}
$('#chain-close').onclick = () => ($('#chain-runner').hidden = true);

$('#chain-run').onclick = async () => {
  const values = {};
  let missing = [];
  $$('#chain-run-forms [data-cvar]').forEach((el) => {
    (values[el.dataset.cvar] ||= {})[el.dataset.name] = el.value;
    if (!el.value.trim()) missing.push(`${+el.dataset.cvar + 1}번째 업무의 ${el.dataset.name}`);
  });
  if (missing.length) { toast(`값을 입력하세요: ${missing.join(', ')}`, 'bad'); return; }
  $('#chain-result').innerHTML = '';
  const job = await runJob({
    kind: 'chain', cid: state.chainRun.chain.id, values,
    checks: $('#chain-opt-checks').checked, allow_changes: $('#chain-opt-allow').checked, headless: $('#chain-opt-headless').checked,
  }, 'chain', [$('#chain-run')], '업무 연결 실행');
  if (job.result) renderChainResult(job.result);
};

function renderChainResult(r) {
  const fileLink = (runDir, f) => `<a href="/files/runs/${encodeURIComponent(runDir.split(/[\\/]/).pop())}/${encodeURIComponent(f)}">${esc(f)}</a>`;
  $('#chain-result').innerHTML = `
    ${r.success ? `<div class="banner ok">✅ 연결된 업무 ${r.steps.length}개를 모두 마쳤습니다</div>`
      : `<div class="banner bad">⛔ ${r.stopped_at ?? ''}번째 업무에서 멈췄습니다<small>${esc(r.stop_message || '')}</small></div>`}
    <div class="table-wrap"><table><thead><tr><th>#</th><th>업무</th><th>결과</th><th>파일</th><th>메시지</th></tr></thead><tbody>
    ${r.steps.map((s) => `<tr><td>${s.step}</td><td>${s.kind === 'excel' ? '📊' : '🌐'} ${esc(s.name)}</td>
      <td>${tag(s.success ? '성공' : '실패', s.success ? 'ok' : 'bad')}</td>
      <td>${s.downloads.map((f) => fileLink(s.run_dir, f)).join(', ')}</td><td>${esc(s.stop_message || '')}</td></tr>`).join('')}
    </tbody></table></div>`;
  animateRows($('#chain-result tbody'));
  if (r.success) confetti();
}

// ================================================================ 🏢 부서 매뉴얼 포털 (별도 서비스) 바로가기
// 이 프로그램은 개인용. 부서와 나눌 매뉴얼은 PDF로 받아 포털에 올린다 (포털은 로그인·부서별 권한)
async function portalInfo() {
  try { return await api('/api/portal'); } catch (e) { return { url: '', alive: false }; }
}
async function refreshPortalLink() {
  const p = await portalInfo();
  $('#portal-link').href = p.url || '#';
  $('#portal-link').classList.toggle('off', !p.alive);
  $('#portal-link').title = p.alive ? `${p.url} (새 탭으로 열림)` : `포털에 연결되지 않음 — ${p.url || '주소 미설정'}`;
}
function openPortalSettings(p, why = '') {
  openStaffModal('부서 매뉴얼 포털', `
    ${why ? `<p class="warn">${esc(why)}</p>` : ''}
    <p class="hint">매뉴얼은 <b>⬇ PDF 다운로드</b>로 받아 포털에 올리세요.</p>
    <label class="rn-label">포털 주소<input id="pt-url" maxlength="200" value="${esc(p.url || '')}" placeholder="http://localhost:8100"></label>
    <div class="actions"><button class="primary" id="pt-save" type="button">저장</button>
      <button class="ghost" id="pt-open" type="button">포털 열기 ↗</button></div>`);
  $('#pt-save').onclick = async () => {
    try {
      const r = await api('/api/portal', { body: { url: $('#pt-url').value } });
      toast(r.alive ? '포털 주소를 저장했습니다 (연결됨)' : '포털 주소를 저장했습니다 (지금은 연결되지 않음 — 포털이 켜져 있는지 확인하세요)', r.alive ? 'ok' : 'info');
      closeStaffModal(); refreshPortalLink();
    } catch (e) { toast(e.message, 'bad'); }
  };
  $('#pt-open').onclick = () => { const u = $('#pt-url').value.trim(); if (u) window.open(u, '_blank', 'noopener'); };
}
if ($('#portal-link')) {   // 포털 링크는 미완성이라 화면에서 잠시 뺌 (index.html 주석) — 다시 넣으면 그대로 동작
  $('#portal-link').onclick = async (e) => {
    e.preventDefault();
    const p = await portalInfo();
    if (p.alive) window.open(p.url, '_blank', 'noopener');
    else openPortalSettings(p, `포털(${p.url || '주소 미설정'})에 연결할 수 없습니다. 포털이 켜져 있는지, 주소가 맞는지 확인하세요.`);
  };
  $('#portal-set').onclick = async () => openPortalSettings(await portalInfo());
  refreshPortalLink();
}

// ================================================================ ✏️ 녹화(매뉴얼) 이름 바꾸기
function renameRecording(rid, cur, done) {
  openStaffModal('이름 바꾸기', `
    <label class="rn-label">새 이름<input id="rn-name" maxlength="80" value="${esc(cur)}"></label>
    <p class="hint">녹화·매크로·매뉴얼 제목이 함께 바뀝니다. AI 직원·업무 연결은 그대로 이어집니다.</p>
    <div class="actions"><button class="primary" id="rn-save" type="button">저장</button>
      <button class="ghost" id="rn-cancel" type="button">취소</button></div>`);
  const go = async () => {
    try {
      const r = await api(`/api/recordings/${encodeURIComponent(rid)}/name`, { method: 'PUT', body: { name: $('#rn-name').value } });
      closeStaffModal();
      toast(`이름을 '${r.name}'(으)로 바꿨습니다`, 'ok');
      done?.(r.name);
    } catch (e) { toast(e.message, 'bad'); }
  };
  $('#rn-save').onclick = go;
  $('#rn-cancel').onclick = closeStaffModal;
  $('#rn-name').onkeydown = (e) => { if (e.key === 'Enter') go(); };
  $('#rn-name').select();
}
$('#rec-rename').onclick = () => {
  const r = (state.recordings || []).find((x) => x.id === state.recId);
  if (r) renameRecording(r.id, r.name, () => loadRecordings().then(loadDetail));
};

// ================================================================ 📁 내 매뉴얼 정리 (개인용 분류 — 부서 공유는 별도 '부서 매뉴얼 포털')
state.lib = { dept: '*', q: '', data: null, sel: new Set(), preview: null };
try { state.lib.dept = localStorage.getItem('libDept') ?? '*'; } catch (e) {}

async function loadLibrary() {
  try { state.lib.data = await api(`/api/library?q=${encodeURIComponent(state.lib.q)}`); } catch (e) { toast(e.message, 'bad'); return; }
  const names = state.lib.data.departments.map((d) => d.name);
  if (state.lib.dept !== '*' && state.lib.dept !== '' && !names.includes(state.lib.dept)) state.lib.dept = '*';
  renderLibrary();
}

const libVisible = () => {
  const { dept, data } = state.lib;
  return data.items.filter((i) => dept === '*' || (dept === '' ? !i.dept : i.dept === dept));
};

function renderLibrary() {
  const { data, dept, sel } = state.lib;
  const total = data.departments.reduce((a, x) => a + x.count, 0) + data.unassigned;
  const li = (key, label, n, tools = '') => `<li class="${dept === key ? 'on' : ''}"><button type="button" class="ld-pick" data-dept="${esc(key)}">
    <span>${label}</span><em>${n}</em></button>${tools}</li>`;
  $('#lib-dept-list').innerHTML = li('*', '📚 전체', total)
    + data.departments.map((d) => li(d.name, `📁 ${esc(d.name)}`, d.count,
      `<span class="ld-tools"><button type="button" class="ld-edit" data-dept="${esc(d.name)}" title="분류 이름 바꾸기" aria-label="분류 이름 바꾸기">✏️</button>
       <button type="button" class="ld-del" data-dept="${esc(d.name)}" title="분류 지우기" aria-label="분류 지우기">🗑</button></span>`)).join('')
    + li('', '📂 분류 없음', data.unassigned);
  $$('#lib-dept-list .ld-pick').forEach((b) => (b.onclick = () => {
    state.lib.dept = b.dataset.dept; state.lib.sel.clear(); state.lib.preview = null; $('#rep-result').innerHTML = ''; $('#rep-apply').disabled = true;
    try { localStorage.setItem('libDept', state.lib.dept); } catch (e) {}
    renderLibrary();
  }));
  $$('#lib-dept-list .ld-edit').forEach((b) => (b.onclick = () => libDeptRename(b.dataset.dept)));
  $$('#lib-dept-list .ld-del').forEach((b) => (b.onclick = () => libDeptDelete(b.dataset.dept)));

  $('#lib-title').textContent = (dept === '*' ? '전체 매뉴얼' : dept === '' ? '분류 없는 매뉴얼' : `${dept}`)
    + (state.lib.q ? ` · '${state.lib.q}' 검색` : '');
  const rows = libVisible();
  const opts = (cur) => `<option value="" ${!cur ? 'selected' : ''}>분류 없음</option>` + data.departments.map((d) =>
    `<option value="${esc(d.name)}" ${d.name === cur ? 'selected' : ''}>${esc(d.name)}</option>`).join('');
  const tbody = $('#lib-table tbody');
  tbody.innerHTML = rows.map((i) => `<tr data-id="${esc(i.id)}">
    <td><input type="checkbox" class="lib-chk" ${sel.has(i.id) ? 'checked' : ''} aria-label="선택"></td>
    <td class="rec-name"><b><span class="kind" title="${KIND_NAME[i.kind] || ''}">${KIND_ICON[i.kind] || '🌐'}</span>${esc(i.name)}
      <button class="rn-btn" type="button" data-rename="${esc(i.id)}" title="이름 바꾸기" aria-label="이름 바꾸기">✏️</button></b>
      ${i.edited ? '<span class="tag warn">직접 수정됨</span>' : ''}${state.lib.q && i.hits ? `<span class="tag blue">내용에 ${i.hits}곳</span>` : ''}</td>
    <td><select class="lib-dept-sel" aria-label="분류">${opts(i.dept)}</select></td>
    <td class="num">${i.steps || '-'}</td><td>${esc(i.updated)}</td>
    <td class="lib-act"><button class="sm" type="button" data-go="${esc(i.id)}">열기 →</button>
      <a class="button sm ghost" href="/api/manuals/${encodeURIComponent(i.id)}/pdf" data-pdf="${esc(i.id)}" title="PDF 다운로드 (개인정보 가리기 확인 후)">PDF</a>
      <button class="ghost sm danger" type="button" data-libdel="${esc(i.id)}" title="이 매뉴얼 삭제 (되돌리기 가능)" aria-label="${esc(i.name)} 삭제">🗑</button></td></tr>`).join('');
  $('#lib-empty').hidden = rows.length > 0;
  $('#lib-empty').textContent = state.lib.q ? '검색 결과가 없습니다.'
    : total ? '이 분류에 넣은 매뉴얼이 없습니다. 다른 목록에서 매뉴얼의 분류를 바꾸거나, 체크한 뒤 "분류로 옮기기"를 누르세요.'
      : '아직 만든 매뉴얼이 없습니다. ① 녹화 → ② 해석 → ③ 매뉴얼에서 만들면 여기에 모입니다.';
  $$('tr', tbody).forEach((tr) => {
    const id = tr.dataset.id;
    $('.lib-chk', tr).onchange = (e) => { e.target.checked ? sel.add(id) : sel.delete(id); libBulkBar(); };
    $('.lib-dept-sel', tr).onchange = async (e) => {
      try { await api('/api/library/assign', { method: 'PUT', body: { rids: [id], dept: e.target.value } }); toast(`'${data.items.find((x) => x.id === id).name}' → ${e.target.value || '분류 없음'}`, 'ok'); loadLibrary(); }
      catch (err) { toast(err.message, 'bad'); }
    };
    $('[data-go]', tr).onclick = () => { state.recId = id; showTab('manual'); };
    $('[data-rename]', tr).onclick = () => renameRecording(id, data.items.find((x) => x.id === id).name, loadLibrary);
    const pdf = $('[data-pdf]', tr);
    if (pdf) pdf.onclick = (e) => { e.preventDefault(); openPrivacy(id); };
    $('[data-libdel]', tr).onclick = () => openLibDelete([id]);
  });
  const ld = data.last_delete;
  $('#lib-del-undo-row').hidden = !ld;
  if (ld) $('#lib-del-undo-msg').textContent = `🗑 ${ld.at}에 ${ld.mode === 'all' ? '녹화까지' : '매뉴얼'} 삭제: `
    + ld.names.slice(0, 3).map((n) => `'${n}'`).join(', ') + (ld.names.length > 3 ? ` 외 ${ld.names.length - 3}개` : '');
  $('#lib-all').checked = rows.length > 0 && rows.every((i) => sel.has(i.id));
  $('#lib-move').innerHTML = opts('__none__').replace('selected', '');
  libBulkBar();
  const last = data.last_replace;
  $('#rep-undo').hidden = !last;
  if (last) $('#rep-undo').title = `${last.at} · '${last.find}' → '${last.replace}' (${last.count}개 매뉴얼)`;
}

// ---------------- 🔒 PDF 반출 전 가리기 확인 (원본은 그대로, 내보내는 PDF에만 적용)
// 글: 개인정보 칸에 입력한 값·주민/전화/이메일/계좌 모양 → '홍*동' 모양 (체크 해제하면 그대로)
// 사진: 끌어서 검은 상자 칠하기, 상자를 누르면 지움. 녹화 때 자동으로 가린 곳은 이미 검게 보임
async function openPrivacy(rid) {
  let d;
  try { d = await api(`/api/manuals/${encodeURIComponent(rid)}/privacy`); } catch (e) { toast(e.message, 'bad'); return; }
  const boxes = JSON.parse(JSON.stringify(d.boxes || {}));
  const nBox = () => Object.values(boxes).reduce((a, b) => a + b.length, 0);
  openStaffModal('🔒 PDF로 내보내기 전 개인정보 가리기', `
    <p class="pv-note">원본 녹화·매뉴얼은 그대로 두고 <b>내보내는 PDF에만</b> 적용합니다.
      ${d.auto_mask === false ? '이 녹화는 자동 가리기를 끄고 녹화했습니다.' : d.auto_masked ? '녹화 때 사진 속 개인정보를 이미 자동으로 가렸습니다 (사진에서 검게 보이는 곳).' : ''}
      자동 감지는 놓칠 수 있으니 사진을 한 번 훑어봐 주세요.</p>
    <div class="vlabel">글자 <small class="hint">체크한 것은 PDF에서 오른쪽 모양으로 바뀝니다</small></div>
    <div class="pv-cands">${(d.candidates || []).map((c, i) => `<label class="pv-cand"><input type="checkbox" data-c="${i}" ${c.on ? 'checked' : ''}>
        <span class="pv-from">${esc(c.text)}</span> → <b>${esc(c.masked)}</b> <small>${esc(c.why)}</small></label>`).join('') || '<p class="hint">자동으로 찾은 개인정보 글자가 없습니다.</p>'}</div>
    <label>더 가릴 글자 <small class="hint">쉼표로 여러 개 (예: 고객 이름, 회사 내부 코드)</small><input id="pv-words" value="${esc((d.words || []).join(', '))}" placeholder="예: 홍길동, 김예시"></label>
    <div class="vlabel">사진 ${d.images.length}장 <small class="hint">가릴 곳을 마우스로 끌어 칠하세요 · 칠한 상자를 누르면 지워집니다</small> <span class="chip" id="pv-count"></span></div>
    <div class="pv-imgs">${d.images.map((im, i) => `<div class="pv-img" data-k="${esc(im.key)}">
        <div class="pv-bar"><b>${i + 1}</b><span class="spacer"></span>
          <button type="button" class="ghost xs" data-all title="이 사진의 상자를 다른 모든 사진의 같은 위치에도">⧉ 모든 사진에 같은 위치</button>
          <button type="button" class="ghost xs danger" data-clear>지우기</button></div>
        <div class="pv-canvas"><img src="${esc(im.url)}" alt="" draggable="false"></div></div>`).join('') || '<p class="hint">이 매뉴얼에는 사진이 없습니다.</p>'}</div>
    <div class="actions"><button class="ghost" id="pv-save">저장만</button><span class="spacer"></span>
      <button class="primary" id="pv-pdf">🔒 가리고 PDF 받기</button></div>`);
  const drawBoxes = (wrap) => {
    const k = wrap.dataset.k, cv = $('.pv-canvas', wrap);
    $$('.pv-box', cv).forEach((x) => x.remove());
    (boxes[k] || []).forEach((b, j) => {
      const el = document.createElement('div');
      el.className = 'pv-box'; el.title = '눌러서 지우기';
      Object.assign(el.style, { left: `${b[0] * 100}%`, top: `${b[1] * 100}%`, width: `${b[2] * 100}%`, height: `${b[3] * 100}%` });
      el.onmousedown = (e) => { e.stopPropagation(); e.preventDefault(); boxes[k].splice(j, 1); drawBoxes(wrap); count(); };
      cv.appendChild(el);
    });
  };
  const count = () => { $('#pv-count').textContent = `칠한 상자 ${nBox()}개`; };
  $$('#sm-body .pv-img').forEach((wrap) => {
    const k = wrap.dataset.k, cv = $('.pv-canvas', wrap);
    drawBoxes(wrap);
    cv.onmousedown = (e) => {   // 끌어서 상자 그리기 (0~1 비율로 저장 — 사진 크기와 상관없이)
      if (e.button !== 0) return;
      e.preventDefault();
      const r = cv.getBoundingClientRect();
      const fx = (x) => Math.min(1, Math.max(0, (x - r.left) / r.width)), fy = (y) => Math.min(1, Math.max(0, (y - r.top) / r.height));
      const x0 = fx(e.clientX), y0 = fy(e.clientY);
      const tmp = document.createElement('div'); tmp.className = 'pv-box drawing'; cv.appendChild(tmp);
      const move = (ev) => {
        const x1 = fx(ev.clientX), y1 = fy(ev.clientY);
        Object.assign(tmp.style, { left: `${Math.min(x0, x1) * 100}%`, top: `${Math.min(y0, y1) * 100}%`, width: `${Math.abs(x1 - x0) * 100}%`, height: `${Math.abs(y1 - y0) * 100}%` });
      };
      const up = (ev) => {
        removeEventListener('mousemove', move); removeEventListener('mouseup', up); tmp.remove();
        const x1 = fx(ev.clientX), y1 = fy(ev.clientY);
        const b = [Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0)];
        if (b[2] > 0.005 && b[3] > 0.005) { (boxes[k] ||= []).push(b.map((v) => Math.round(v * 10000) / 10000)); drawBoxes(wrap); count(); }
      };
      addEventListener('mousemove', move); addEventListener('mouseup', up);
    };
    $('[data-clear]', wrap).onclick = () => { delete boxes[k]; drawBoxes(wrap); count(); };
    $('[data-all]', wrap).onclick = () => {
      const src = boxes[k] || [];
      if (!src.length) { toast('먼저 이 사진에 상자를 칠하세요', 'info'); return; }
      $$('#sm-body .pv-img').forEach((w) => { if (w !== wrap) { boxes[w.dataset.k] = [...(boxes[w.dataset.k] || []), ...src.map((b) => [...b])]; drawBoxes(w); } });
      count(); toast('다른 사진의 같은 위치에도 칠했습니다', 'ok');
    };
  });
  count();
  const save = async () => {
    const skip = (d.candidates || []).filter((c, i) => !$(`#sm-body [data-c="${i}"]`).checked).map((c) => c.text);
    const words = $('#pv-words').value.split(',').map((x) => x.trim()).filter(Boolean);
    await api(`/api/manuals/${encodeURIComponent(rid)}/privacy`, { method: 'PUT', body: { boxes, skip, words } });
  };
  $('#pv-save').onclick = async () => { try { await save(); toast('가리기 설정을 저장했습니다', 'ok'); } catch (e) { toast(e.message, 'bad'); } };
  $('#pv-pdf').onclick = async (e) => {
    const btn = e.currentTarget;
    btn.classList.add('loading'); btn.disabled = true;
    try {
      await save();
      const r = await fetch(`/api/manuals/${encodeURIComponent(rid)}/pdf`);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `PDF를 만들지 못했습니다 (${r.status})`);
      const name = decodeURIComponent((r.headers.get('Content-Disposition') || '').match(/filename\*=UTF-8''([^;]+)/)?.[1] || '') || '매뉴얼.pdf';
      const a = document.createElement('a');
      a.href = URL.createObjectURL(await r.blob()); a.download = name; a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      closeStaffModal(); toast('개인정보를 가린 PDF를 받았습니다', 'ok');
    } catch (err) { toast(err.message, 'bad'); }
    btn.classList.remove('loading'); btn.disabled = false;
  };
}

function libBulkBar() {
  const n = state.lib.sel.size;
  $('#lib-bulk').hidden = !n;
  $('#lib-sel-n').textContent = n;
}

$('#lib-all').onchange = (e) => {
  libVisible().forEach((i) => (e.target.checked ? state.lib.sel.add(i.id) : state.lib.sel.delete(i.id)));
  renderLibrary();
};
$('#lib-sel-clear').onclick = () => { state.lib.sel.clear(); renderLibrary(); };
$('#lib-move-go').onclick = async () => {
  const dept = $('#lib-move').value;
  try {
    await api('/api/library/assign', { method: 'PUT', body: { rids: [...state.lib.sel], dept } });
    toast(`${state.lib.sel.size}개를 ${dept || '분류 없음'}(으)로 옮겼습니다`, 'ok');
    state.lib.sel.clear(); loadLibrary();
  } catch (e) { toast(e.message, 'bad'); }
};
let libSearchTimer;
$('#lib-q').oninput = (e) => {
  clearTimeout(libSearchTimer);
  libSearchTimer = setTimeout(() => { state.lib.q = e.target.value.trim(); loadLibrary(); }, 300);
};
$('#lib-dept-form').onsubmit = async (e) => {
  e.preventDefault();
  const name = $('#lib-dept-name').value;
  try { await api('/api/library/departments', { body: { name } }); $('#lib-dept-name').value = ''; toast(`'${name.trim()}' 분류를 만들었습니다`, 'ok'); loadLibrary(); }
  catch (err) { toast(err.message, 'bad'); }
};

function libDeptRename(old) {
  openStaffModal('분류 이름 바꾸기', `
    <label class="rn-label">새 분류 이름<input id="ld-name" maxlength="30" value="${esc(old)}"></label>
    <div class="actions"><button class="primary" id="ld-save" type="button">저장</button></div>`);
  const go = async () => {
    try {
      await api('/api/library/departments', { method: 'PUT', body: { old, new: $('#ld-name').value } });
      if (state.lib.dept === old) state.lib.dept = $('#ld-name').value.trim();
      closeStaffModal(); toast('분류 이름을 바꿨습니다', 'ok'); loadLibrary();
    } catch (e) { toast(e.message, 'bad'); }
  };
  $('#ld-save').onclick = go;
  $('#ld-name').onkeydown = (e) => { if (e.key === 'Enter') go(); };
}

function libDeptDelete(name) {
  const n = state.lib.data.departments.find((d) => d.name === name)?.count || 0;
  openStaffModal('분류 지우기', `<p>'<b>${esc(name)}</b>' 분류를 지울까요?</p>
    <p class="hint">${n ? `이 분류의 매뉴얼 ${n}개는 지워지지 않고 <b>분류 없음</b>으로 옮겨집니다.` : '이 분류에는 매뉴얼이 없습니다.'}</p>
    <div class="actions"><button class="primary danger" id="ld-del-go" type="button">지우기</button>
      <button class="ghost" id="ld-del-no" type="button">취소</button></div>`);
  $('#ld-del-no').onclick = closeStaffModal;
  $('#ld-del-go').onclick = async () => {
    try {
      await api('/api/library/departments', { method: 'DELETE', body: { name } });
      if (state.lib.dept === name) state.lib.dept = '*';
      closeStaffModal(); toast(`'${name}' 분류를 지웠습니다`, 'ok'); loadLibrary();
    } catch (e) { toast(e.message, 'bad'); }
  };
}

// ---------------- 🔁 여러 매뉴얼 한꺼번에 바꾸기 (AI 없이 찾아 바꾸기)
const repTargets = () => ($('#rep-scope').checked ? [...state.lib.sel] : libVisible().map((i) => i.id));
$('#rep-preview').onclick = async () => {
  const find = $('#rep-find').value, repl = $('#rep-new').value;
  const rids = repTargets();
  if (!find) { toast('찾을 내용을 입력하세요', 'bad'); $('#rep-find').focus(); return; }
  if (!rids.length) { toast($('#rep-scope').checked ? '목록에서 매뉴얼을 체크하세요' : '목록에 매뉴얼이 없습니다', 'bad'); return; }
  try {
    const list = await api('/api/library/replace/preview', { body: { find, replace: repl, rids } });
    state.lib.preview = { find, repl, list };
    const mark = (s) => `${esc(s.before)}<del>${esc(s.old)}</del><ins>${esc(s.new)}</ins>${esc(s.after)}`;
    $('#rep-result').innerHTML = list.length
      ? `<p class="rep-sum"><b>${list.length}개 매뉴얼</b>에서 <b>${list.reduce((a, x) => a + x.count, 0)}곳</b>을 바꿉니다. 빼고 싶은 매뉴얼은 체크를 끄세요.</p>
         <ul class="rep-list">${list.map((m) => `<li><label><input type="checkbox" class="rep-chk" value="${esc(m.id)}" checked>
           <b>${esc(m.name)}</b> <span class="tag blue">${m.count}곳</span></label>
           <ul>${m.snippets.map((s) => `<li>${mark(s)}</li>`).join('')}${m.count > m.snippets.length ? `<li class="hint">… 외 ${m.count - m.snippets.length}곳</li>` : ''}</ul></li>`).join('')}</ul>`
      : `<p class="hint">'${esc(find)}'이(가) 들어 있는 매뉴얼이 없습니다.</p>`;
    $('#rep-apply').disabled = !list.length;
    $('#rep-msg').textContent = '';
  } catch (e) { toast(e.message, 'bad'); }
};
['#rep-find', '#rep-new', '#rep-scope'].forEach((s) => $(s).addEventListener('input', () => { $('#rep-apply').disabled = true; }));
$('#rep-apply').onclick = async () => {
  const p = state.lib.preview;
  if (!p || p.find !== $('#rep-find').value || p.repl !== $('#rep-new').value) { toast('미리보기를 다시 눌러 주세요', 'bad'); return; }
  const rids = $$('#rep-result .rep-chk:checked').map((c) => c.value);
  if (!rids.length) { toast('바꿀 매뉴얼을 하나 이상 체크하세요', 'bad'); return; }
  try {
    const r = await api('/api/library/replace/apply', { body: { find: p.find, replace: p.repl, rids } });
    toast(`${r.changed.length}개 매뉴얼에서 ${r.count}곳을 바꿨습니다`, 'ok');
    $('#rep-msg').textContent = `✅ ${r.changed.length}개 매뉴얼, ${r.count}곳 바꿈 — 잘못 바꿨으면 [↶ 방금 바꾼 것 되돌리기]`;
    $('#rep-result').innerHTML = ''; $('#rep-apply').disabled = true; state.lib.preview = null;
    loadLibrary();
  } catch (e) { toast(e.message, 'bad'); }
};
// ---------------- 🗑 매뉴얼 삭제: 보관함(trash/)으로 옮기고, 마지막 삭제는 [↶ 되돌리기]
function openLibDelete(rids) {
  const items = rids.map((id) => state.lib.data.items.find((x) => x.id === id)).filter(Boolean);
  if (!items.length) return;
  const names = items.slice(0, 5).map((i) => `<li>${esc(i.name)}</li>`).join('') + (items.length > 5 ? `<li>외 ${items.length - 5}개</li>` : '');
  openStaffModal(`🗑 매뉴얼 ${items.length}개 삭제`, `
    <ul class="ld-names">${names}</ul>
    <label class="opt"><input type="radio" name="ld-mode" value="manual" checked><span><b>매뉴얼만 삭제</b>
      <small>녹화·매크로는 남습니다. ③ 매뉴얼에서 언제든 다시 만들 수 있습니다.</small></span></label>
    <label class="opt"><input type="radio" name="ld-mode" value="all"><span><b>녹화까지 모두 삭제</b>
      <small>녹화(사진)·매뉴얼·매크로·실행 결과를 함께 지웁니다. AI 직원·업무 연결이 쓰는 매크로면 지우지 않습니다.</small></span></label>
    <p class="hint">바로 없어지지 않고 보관함(trash 폴더)으로 옮겨집니다. 마지막 삭제는 [↶ 되돌리기]로 되살릴 수 있습니다.</p>
    <div class="actions"><button class="primary danger" id="ld-go" type="button">삭제</button>
      <button class="ghost" id="ld-cancel" type="button">취소</button></div>`);
  $('#ld-cancel').onclick = closeStaffModal;
  $('#ld-go').onclick = async (e) => {
    const btn = e.currentTarget;
    const mode = $('input[name=ld-mode]:checked').value;
    btn.disabled = true;
    try {
      const r = await api('/api/library/delete', { body: { rids, mode } });
      closeStaffModal();
      rids.forEach((id) => state.lib.sel.delete(id));
      if (mode === 'all' && rids.includes(state.recId)) state.recId = '';
      toast(`${r.count}개 ${mode === 'all' ? '녹화·매뉴얼' : '매뉴얼'}을 삭제했습니다 (↶ 되돌리기 가능)`, 'ok');
      await loadLibrary();
      loadRecordings().catch(() => {});
    } catch (err) { btn.disabled = false; toast(err.message, 'bad'); }
  };
}
$('#lib-del-go').onclick = () => openLibDelete([...state.lib.sel]);
$('#lib-del-undo').onclick = async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    const r = await api('/api/library/delete/undo', { body: {} });
    toast(`되돌렸습니다: ${r.names.map((n) => `'${n}'`).join(', ')}`
      + (r.skipped.length ? ` (같은 이름이 새로 생긴 ${r.skipped.length}개는 건너뜀)` : ''), 'ok');
    await loadLibrary();
    loadRecordings().catch(() => {});
  } catch (err) { toast(err.message, 'bad'); }
  btn.disabled = false;
};

$('#rep-undo').onclick = async () => {
  try {
    const r = await api('/api/library/replace/undo', { body: {} });
    toast(`${r.restored.length}개 매뉴얼을 되돌렸습니다`, 'ok');
    $('#rep-msg').textContent = r.skipped.length ? `⚠ 그 뒤에 다시 고친 매뉴얼은 되돌리지 않았습니다: ${r.skipped.join(', ')} (매뉴얼 탭의 ↶ 이전 버전으로 되돌릴 수 있음)` : '↶ 되돌렸습니다';
    loadLibrary();
  } catch (e) { toast(e.message, 'bad'); }
};

// ================================================================ 👥 AI 직원 현황판
// 직원 한 명 = 업무(매크로) 하나를 맡은 담당자. 팀장(사용자)이 지시 → 결재 → 직원이 혼자 근무 → 결과 보고

const STAFF_STATUS = {
  pending: { label: '결재 대기', cls: 'warn', order: 0 },
  asking: { label: '결재 대기 · 근무 중', cls: 'warn', order: 0 },
  stopped: { label: '멈춤 · 확인 필요', cls: 'bad', order: 1 },
  failed: { label: '실패 · 확인 필요', cls: 'bad', order: 1 },
  partial: { label: '일부 빠짐 · 확인 필요', cls: 'warn', order: 1 },
  working: { label: '근무 중', cls: 'blue', order: 2 },
  approved: { label: '시작 준비', cls: 'blue', order: 2 },
  queued: { label: '🚦 순서 기다림', cls: 'blue', order: 2 },
  done: { label: '완료 보고', cls: 'ok', order: 3 },
  idle: { label: '대기', cls: '', order: 4 },
};
const STEP_ICON = { recv: '📥', run: '▶', calc: '🧮', ai: '🤖', approve: '📝', output: '📦' };
const STEP_LABEL = { recv: '다른 직원 결과 받기', run: '개별 업무 실행', calc: '계산·합치기', ai: 'AI에게 시키기', approve: '팀장 확인', output: '결과물 만들기' };
state.staff = { list: [], avatars: [], summary: {} };
const prevStaffStatus = {};
const runFile = (run, f) => `<a href="/files/runs/${encodeURIComponent(run)}/${encodeURIComponent(f)}">${esc(f)}</a>`;
// runs/ 기준 상대 경로 링크 (업무 묶음 결과물)
const relFile = (p) => `<a href="/files/runs/${p.split('/').map(encodeURIComponent).join('/')}">${esc(p.split('/').pop())}</a>`;
const BUSY = ['working', 'pending', 'approved', 'asking', 'queued'];
const WEEKK = '월화수목금토일';
// 예약 근무 설정 → "매주 월,수 09:00"
function scheduleText(sc) {
  if (!sc?.on) return '';
  const when = sc.kind === 'weekly' ? `매주 ${(sc.days || []).map((d) => WEEKK[d]).join(',')}`
    : sc.kind === 'monthly' ? `매달 ${sc.day}일` : sc.kind === 'weekdays' ? '평일' : '매일';
  return `${when} ${sc.time}`;
}

async function loadStaff() {
  try {
    const d = await api('/api/staff');
    state.staff = { list: d.staff, avatars: d.avatars, summary: d.summary };
  } catch (e) { return; }
  // 근무가 끝나거나 중간 결재가 오면 알림으로 보고
  state.staff.list.forEach((s) => {
    const before = prevStaffStatus[s.id];
    if (['working', 'asking'].includes(before) && ['done', 'partial', 'stopped', 'failed'].includes(s.status)) {
      toast(`${s.avatar} ${s.name}: ${s.status === 'done' ? '업무를 마쳤습니다' : s.status === 'partial' ? '일부를 빼고 마쳤습니다' : '업무 중 멈췄습니다 — 확인해 주세요'}`,
        s.status === 'done' ? 'ok' : 'bad', { label: '보기', onClick: () => showTab('staff') });
    }
    if (before && before !== 'asking' && s.status === 'asking') {
      toast(`${s.avatar} ${s.name}: 결재가 필요합니다 — ${s.approval?.question || ''}`.slice(0, 120), 'info', { label: '보기', onClick: () => showTab('staff') });
    }
    prevStaffStatus[s.id] = s.status;
  });
  renderTeamMini();
  if (state.tab === 'staff') renderStaff();
}

// 사이드바 요약 + 메뉴 배지 (결재 대기·확인 필요 수)
function renderTeamMini() {
  const { list, summary } = state.staff;
  $('#tm-total').textContent = `${summary.total || 0}명`;
  $('#tm-faces').innerHTML = list.slice(0, 6).map((s) =>
    `<span class="tm-face st-${s.status}" title="${esc(s.name)} · ${esc(STAFF_STATUS[s.status]?.label || '')}">${s.avatar}</span>`).join('')
    + (list.length > 6 ? `<span class="tm-more">+${list.length - 6}</span>` : '');
  const parts = [];
  if (summary.working) parts.push(`<b class="c-blue">근무 중 ${summary.working}</b>`);
  if (summary.pending) parts.push(`<b class="c-warn">결재 대기 ${summary.pending}</b>`);
  if (summary.attention) parts.push(`<b class="c-bad">확인 필요 ${summary.attention}</b>`);
  if (summary.done) parts.push(`<b class="c-ok">완료 ${summary.done}</b>`);
  $('#tm-stats').innerHTML = parts.join(' · ') || (summary.total ? '모두 대기 중' : '직원을 고용해 업무를 맡겨 보세요');
  const need = (summary.pending || 0) + (summary.attention || 0);
  const nb = $('#nav-staff-badge');
  nb.hidden = !need; nb.textContent = need;
  $('#team-mini').dataset.tip = `AI 직원 ${summary.total || 0}명${need ? ` · 확인할 일 ${need}건` : ''}`;
}
$('#team-mini').onclick = () => showTab('staff');

function renderStaff() {
  const { list, summary } = state.staff;
  $('#team-stats').innerHTML = [
    ['👥', '전체', summary.total], ['⚙️', '근무 중', summary.working], ['📝', '결재 대기', summary.pending],
    ['⚠️', '확인 필요', summary.attention], ['✅', '완료 보고', summary.done],
  ].map(([i, l, n]) => `<div class="ts"><i>${i}</i><b>${n || 0}</b><span>${l}</span></div>`).join('');
  $('#staff-empty').hidden = list.length > 0;
  const sorted = [...list].sort((a, b) => (STAFF_STATUS[a.status]?.order ?? 9) - (STAFF_STATUS[b.status]?.order ?? 9));
  const html = sorted.map(staffCard).join('');
  if (html === state.staffHtml) return;   // 바뀐 게 없으면 다시 그리지 않음 (깜박임 방지)
  state.staffHtml = html;
  $('#staff-grid').innerHTML = html;
  $$('#staff-grid [data-act]').forEach((b) => (b.onclick = () =>
    staffAction(b.dataset.act, b.closest('[data-sid]').dataset.sid, b.dataset)));
}

const stepChain = (steps) => `<ol class="sc-chain">${steps.map((st) =>
  `<li title="${esc(STEP_LABEL[st.type] || st.type)}"><i>${STEP_ICON[st.type] || '•'}</i>${esc(st.name)}</li>`).join('')}</ol>`;

function staffCard(s) {
  const st = STAFF_STATUS[s.status] || STAFF_STATUS.idle;
  const t = s.task || {};
  const last = (s.history || [])[0];
  const busy = BUSY.includes(s.status);
  const duties = s.duties || [];
  const duty = duties.find((d) => d.id === t.duty);
  let body = '';
  if (s.status === 'pending') {
    const vals = Object.entries(t.plan?.values || {});
    body = `<div class="sc-box approve">
      <b>📝 결재 요청 · ${esc(t.duty_name || '')}</b>
      <p>${duty?.verified ? `"${esc(t.note)}" 업무를 <b>오늘 수행할까요?</b>`
        : `"${esc(t.note)}" 업무를 <b>처음</b> 수행합니다. 순서와 값을 확인하고 승인해 주세요.`}</p>
      ${stepChain(t.plan?.steps || [])}
      ${vals.length ? `<ul class="sc-vals">${vals.map(([k, v]) => `<li><span>${esc(k)}</span><b>${esc(v)}</b></li>`).join('')}</ul>` : ''}
      <p class="sc-meta">승인하면 데이터를 바꾸는 단계까지 실행합니다. 개별 업무가 실패하면 멈추고 물어봅니다.</p>
      <div class="actions"><button class="primary sm" data-act="approve">✔ 승인하고 시작</button><button class="ghost sm" data-act="reject">반려</button></div>
    </div>`;
  } else if (s.status === 'queued') {
    body = `<div class="sc-box work"><b>🚦 순서를 기다리는 중</b> · ${esc(t.duty_name || '')}
      <p class="sc-meta">${esc(t.queue_reason || '')} — 끝나면 자동으로 시작합니다 (Excel 업무와 같은 사이트 업무는 한 명씩)</p></div>`;
  } else if (['working', 'approved', 'asking'].includes(s.status)) {
    const p = s.progress || { done: 0, total: t.plan?.total || 0 };
    const pct = p.total ? Math.round((p.done / p.total) * 100) : 0;
    const a = s.approval;
    body = `<div class="sc-box work">
      <div class="sc-prog"><span style="width:${pct}%"></span></div>
      <p class="sc-meta"><b>${p.done}/${p.total}단계 · ${pct}%</b> — ${esc(t.duty_name || '')} "${esc(t.note || '')}"</p>
      ${p.current ? `<p class="sc-now">지금: ${esc(p.current)}</p>` : ''}
      ${!a && p.last ? `<p class="sc-last">${esc(p.last.trim())}</p>` : ''}
    </div>
    ${a ? `<div class="sc-box approve"><b>📝 근무 중 결재 요청</b><p>${esc(a.question)}</p>
      ${a.preview ? `<pre class="sc-preview">${esc(a.preview)}</pre>` : ''}
      <div class="actions">${a.options.map((o, i) => `<button class="${i === 0 ? 'primary' : 'ghost'} sm" data-act="answer" data-choice="${esc(o)}">${esc(o)}</button>`).join('')}</div></div>` : ''}`;
  } else if (['done', 'partial', 'stopped', 'failed'].includes(s.status) && last) {
    const ai = (last.ai_texts || [])[0];
    body = `<div class="sc-box report ${s.status === 'done' ? 'done' : 'stopped'}">
      <b>${s.status === 'done' ? '✅ 완료 보고' : s.status === 'partial' ? '🟡 일부 빠짐' : '⚠️ 문제 보고'} · ${esc(last.duty || '')}</b>
      <p>${esc(last.summary)}</p>
      ${(last.steps || []).some((x) => x.status !== 'done') ? `<ul class="sc-steps">${last.steps.map((x) =>
        `<li>${x.status === 'done' ? '✅' : '❌'} ${esc(x.name)}${x.status !== 'done' ? ` — ${esc(x.message || '')}` : ''}</li>`).join('')}</ul>` : ''}
      ${ai ? `<div class="sc-ai-open"><div class="sc-ai-head">🤖 <b>${esc(ai.name)}</b> <small>AI 작성</small>
          <button class="ghost xs" data-act="ai-full" title="AI가 쓴 글 전체를 크게 보기">🔍 크게 보기</button></div>
        <div class="md">${mdLite(ai.text)}</div></div>` : ''}
      ${(last.files || []).length ? `<p class="sc-files">📎 ${last.files.map(relFile).join(', ')}</p>` : ''}
      <div class="actions"><button class="sm" data-act="ack">확인했습니다</button></div>
    </div>`;
  } else if (last) {
    body = `<p class="sc-recent">최근: ${esc(last.at.slice(5, 16).replace('T', ' '))} · ${esc(last.duty || '')} ${esc(last.summary)}</p>
      ${(last.ai_texts || []).length ? `<button class="ghost sm sc-ai-btn" data-act="ai-full">🤖 지난 근무 AI 글 보기 (${esc(last.ai_texts[0].name)})</button>` : ''}`;
  }
  return `<article class="staff-card st-${s.status}" data-sid="${esc(s.id)}">
    <div class="sc-top">
      <div class="sc-ava">${s.avatar}</div>
      <div class="sc-id"><b>${esc(s.name)} <button class="ghost xs sc-rename" data-act="rename" title="직원·업무 묶음 이름 바꾸기" aria-label="${esc(s.name)} 이름 바꾸기">✏️ 이름</button></b><small>담당 업무 ${duties.length}개${s.runs ? ` · 근무 ${s.runs}회 · 성공률 <b class="${s.rate >= 80 ? 'c-okd' : s.rate >= 50 ? 'c-warnd' : 'c-badd'}">${s.rate}%</b>` : ''}${s.role ? ` · ${esc(s.role)}` : ''}</small></div>
      <button class="ghost xs sc-set" data-act="settings" title="설정·담당 업무·해고" aria-label="${esc(s.name)} 설정">⚙ 설정</button>
    </div>
    <div class="sc-tags">${tag(st.label, st.cls)}
      ${s.ask_each_time ? '<span class="chip" title="AI 판단이 필요할 때마다 보고받기">🔔 수시 보고</span>' : ''}</div>
    <ul class="sc-duties">${duties.map((d) => `<li>
        <span class="sd-name" title="${esc(d.steps.map((x) => `${STEP_ICON[x.type]} ${x.name}`).join('  →  '))}">${esc(d.name)}
          <small>${d.steps.length}단계 · ${d.verified ? '✔ 검증' : '🎓 첫 근무 전'}${d.schedule?.on ? ` · <b class="c-sched">⏰ ${esc(scheduleText(d.schedule))}</b>` : ''}${d.after?.on ? ` · <b class="c-sched">🔗 ${esc((d.after.staff || []).map((id) => (state.staff.list.find((x) => x.id === id) || {}).name || '?').join('·'))} 끝나면</b>` : ''}</small></span>
        <button class="sm" data-act="assign" data-did="${esc(d.id)}" ${busy ? 'disabled' : ''} title="이 업무 묶음 지시">📋 지시</button>
        <button class="ghost xs" data-act="schedule" data-did="${esc(d.id)}" title="자동 근무: 정해진 시각에, 또는 다른 직원이 끝나면 이어서">⏰</button>
        <button class="ghost xs" data-act="manual" data-did="${esc(d.id)}" title="매뉴얼">📘</button></li>`).join('')
      || '<li class="sd-empty">맡은 업무 묶음이 없습니다</li>'}</ul>
    ${body}
    <div class="sc-foot">
      <button class="sm" data-act="talk-assign" ${busy || !duties.length ? 'disabled' : ''} title="말로 일을 시키면 AI가 업무 묶음과 값을 골라 지시 창에 채웁니다">💬 말로 지시</button>
      <button class="ghost sm" data-act="add-duty" ${busy ? 'disabled' : ''}>＋ 업무 묶음</button>
      <button class="ghost sm" data-act="history">🗂 기록 ${s.history_count || 0}</button>
    </div>
  </article>`;
}

async function staffAction(act, sid, data = {}) {
  const s = state.staff.list.find((x) => x.id === sid);
  try {
    if (act === 'approve') {
      await api(`/api/staff/${sid}/approve`, { body: {} });
      toast(`${s.avatar} ${s.name}: 근무를 시작합니다`, 'ok');
    } else if (act === 'reject') {
      await api(`/api/staff/${sid}/reject`, { body: {} });
      toast(`${s.name}의 업무를 반려했습니다`, 'info');
    } else if (act === 'answer') {
      await api(`/api/staff/${sid}/answer`, { body: { choice: data.choice } });
      toast(`결재했습니다: ${data.choice}`, 'ok');
    } else if (act === 'ack') {
      await api(`/api/staff/${sid}/ack`, { body: {} });
    } else if (act === 'assign') return openAssign(s, data.did);
    else if (act === 'settings') return openStaffSettings(s);
    else if (act === 'rename') return openStaffRename(s);
    else if (act === 'ai-full') return openAiTexts(s, (s.history || [])[0]);
    else if (act === 'history') return openStaffHistory(s);
    else if (act === 'manual') return openStaffManual(s, data.did);
    else if (act === 'add-duty') return openDutyEditor({ staff: s });
    else if (act === 'talk-assign') return openTalkAssign(s);
    else if (act === 'schedule') return openSchedule(s, data.did);
  } catch (e) { toast(e.message, 'bad'); }
  loadStaff();
}

// ---------------- 직원 창 (고용·지시·설정·기록 공통)
function openStaffModal(title, html) {
  $('#sm-title').textContent = title;
  $('#sm-body').innerHTML = html;
  $('#staff-modal').hidden = false;
  setTimeout(() => $('#sm-body input:not([type=radio]):not([type=checkbox]), #sm-body select')?.focus(), 50);
}
const closeStaffModal = () => ($('#staff-modal').hidden = true);
$('#sm-close').onclick = closeStaffModal;
$('#staff-modal').onclick = (e) => { if (e.target.id === 'staff-modal') closeStaffModal(); };
addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('#staff-modal').hidden) closeStaffModal(); });

const avatarPicker = (cur) => `<div class="ava-pick" role="radiogroup" aria-label="얼굴">${state.staff.avatars.map((a, i) =>
  `<label><input type="radio" name="ava" value="${a}" ${a === cur || (!cur && i === state.staff.list.length % state.staff.avatars.length) ? 'checked' : ''}><span>${a}</span></label>`).join('')}</div>`;
const staffOptions = (s = {}) => `
  <label class="opt"><input type="checkbox" id="sf-daily" ${s.confirm_daily !== false ? 'checked' : ''}><span><b>근무 시작 전에 "오늘 수행할까요?" 묻기</b>
    <small>끄면 검증이 끝난 업무 묶음은 지시하자마자 바로 근무합니다. 첫 근무는 항상 결재를 받습니다.</small></span></label>
  <label class="opt"><input type="checkbox" id="sf-each" ${s.ask_each_time ? 'checked' : ''}><span><b>AI 판단이 필요할 때마다 보고받기</b>
    <small>켜 두면 데이터를 바꾸는 단계마다 멈추고 묻습니다. 끄면 검증된 업무는 질문 없이 끝까지 하고, 개별 업무가 실패하거나 끝나면 보고합니다.</small></span></label>`;

// 고용 창 위쪽: [🎬 녹화한 업무로] / [💬 말로 설명해서]
const hireModeTabs = (mode) => `<div class="seg hire-seg" role="tablist">
  <button type="button" class="${mode === 'rec' ? 'on' : ''}" data-hm="rec">🎬 만들어 둔 업무로</button>
  <button type="button" class="${mode === 'talk' ? 'on' : ''}" data-hm="talk">💬 말로 설명해서</button></div>`;
function bindHireTabs() {
  $$('#sm-body [data-hm]').forEach((b) => (b.onclick = () => (b.dataset.hm === 'talk' ? openTalkHire() : openHire())));
}

// 만들어 둔 업무로 고용: 개별 업무 하나 / 여러 업무를 묶어서(직접 조립)
async function openHire(preselect = '') {
  if (!state.staff.avatars.length) await loadStaff();
  let macros = [];
  try { macros = (await api('/api/macros')).filter((m) => !m.is_eval); } catch (e) {}
  if (!macros.length) {
    openStaffModal('👤 AI 직원 고용', `${hireModeTabs('rec')}<p>녹화로 가르치거나 말로 만든 업무(매크로)가 아직 없습니다.</p><p class="hint">① 녹화 → ② 해석에서 <b>매크로 만들기</b>까지 하거나, 위의 <b>💬 말로 설명해서</b>로 고용하세요.</p>
      <div class="actions"><button class="ghost" data-go-tab="record">🎬 업무 녹화하러 가기</button><button class="primary" data-hm="talk">💬 말로 설명해서 고용</button></div>`);
    bindGoTabs($('#sm-body')); bindHireTabs();
    return;
  }
  openStaffModal('👤 AI 직원 고용', `${hireModeTabs('rec')}
    <div class="form-grid">
      <label>직원 이름<input id="sf-name" maxlength="20" placeholder="예: 김점검"></label>
      <label>하는 일 메모<input id="sf-role" maxlength="80" placeholder="(선택) 예: 시장 조사·비교 담당"></label>
    </div>
    <div class="vlabel">얼굴</div>${avatarPicker()}
    <div class="vlabel">맡길 업무</div>
    <div class="hire-pick">
      <label class="opt"><input type="radio" name="hk" value="one" checked><span><b>개별 업무 하나</b>
        <select id="sf-macro">${macros.map((m) => `<option value="${esc(m.id)}" ${m.id === preselect ? 'selected' : ''}>${m.kind === 'excel' ? '📊' : '🌐'} ${esc(m.name || m.id)} · ${m.steps}단계</option>`).join('')}</select></span></label>
      <label class="opt"><input type="radio" name="hk" value="bundle"><span><b>여러 업무를 묶어서 (업무 묶음)</b>
        <small>개별 업무 여러 개 + 계산·합치기 + AI에게 시키기 + 팀장 확인 + 결과물을 순서대로 이어 붙입니다. 다음 화면에서 조립합니다.</small></span></label>
    </div>
    ${staffOptions()}
    <p class="hint">담당 업무 묶음은 고용한 뒤에도 직원 카드의 <b>＋ 업무 묶음</b>으로 더 맡길 수 있습니다.</p>
    <div class="actions"><button class="primary" id="sf-hire">＋ 고용하기</button></div>`);
  bindGoTabs($('#sm-body')); bindHireTabs();
  $('#sf-macro').onfocus = () => ($('#sm-body input[name=hk][value=one]').checked = true);
  const info = () => ({ name: $('#sf-name').value, role: $('#sf-role').value, avatar: $('#sm-body input[name=ava]:checked')?.value,
    confirm_daily: $('#sf-daily').checked, ask_each_time: $('#sf-each').checked });
  $('#sf-hire').onclick = async () => {
    if ($('#sm-body input[name=hk]:checked').value === 'bundle') return openDutyEditor({ hire: info() });
    try {
      const s = await api('/api/staff', { body: { macro: $('#sf-macro').value, ...info() } });
      closeStaffModal();
      toast(`${s.avatar} ${s.name} 직원을 고용했습니다. 업무를 지시해 보세요`, 'ok');
      showTab('staff');
      confetti();
    } catch (e) { toast(e.message, 'bad'); }
  };
}
// ---------------- 💬 말로 설명해서 고용: 설명 → AI 되묻기 → 계획 결재 → 첫 근무(교육) → 결과 확인 → 고용
state.talk = {};
const TALK_STEPS = ['설명', '되묻기', '계획 결재', '첫 근무', '결과 확인'];
const talkProgress = (n) => `<ol class="talk-steps">${TALK_STEPS.map((t, i) =>
  `<li class="${i < n ? 'done' : i === n ? 'on' : ''}"><b>${i + 1}</b>${t}</li>`).join('')}</ol>`;

async function openTalkHire(keep = false) {
  if (!state.staff.avatars.length) await loadStaff();
  if (!keep) state.talk = {};
  const t = state.talk;
  const favs = state.favorites || [];
  const fe = t.forEditor;   // 업무 묶음의 빈 개별 업무를 채우는 중이면 고용 없이 업무만 만든다
  openStaffModal(fe ? '💬 말로 개별 업무 만들기 (업무 묶음용)' : '👤 AI 직원 고용', `${fe ? '' : hireModeTabs('talk')}${talkProgress(0)}
    ${state.hasKey ? '' : '<p class="warn">AI가 연결되어 있지 않아 말로 고용하기를 쓸 수 없습니다 (.env에 AI 설정).</p>'}
    <label>어떤 업무를 맡길까요? <small>평소 말하듯이 설명하세요</small>
      <textarea id="tk-goal" rows="4" placeholder="예: 매일 아침 그룹웨어 공지사항에서 이번 주에 마감되는 항목만 골라 제목·마감일·담당 부서를 엑셀로 정리해줘">${esc(t.goal || '')}</textarea></label>
    <label>시작 사이트 주소 <small>즐겨찾기에서 고르거나 직접 입력</small>
      <input id="tk-url" list="tk-favs" placeholder="https://..." value="${esc(t.url || '')}">
      <datalist id="tk-favs">${favs.map((f) => `<option value="${esc(f.url)}">${esc(f.name)}</option>`).join('')}</datalist></label>
    ${fe ? '' : `<div class="form-grid">
      <label>직원 이름<input id="sf-name" maxlength="20" placeholder="예: 박공지" value="${esc(t.name || '')}"></label>
      <div><div class="vlabel">얼굴</div>${avatarPicker(t.avatar)}</div>
    </div>
    ${staffOptions(t.opts || {})}`}
    <p class="sm-note">AI가 묻고 → 계획 결재 → 한 번 해 봅니다. 금융 거래는 막혀 있습니다.</p>
    <div id="tk-recent"></div>
    <div class="actions">${fe ? '<button class="ghost" id="tk-cancel-fe">← 업무 묶음으로 돌아가기</button>' : ''}<span class="spacer"></span><button class="primary" id="tk-next" ${state.hasKey ? '' : 'disabled'}>💬 AI에게 설명하기</button></div>`);
  bindHireTabs();
  if (fe) $('#tk-cancel-fe').onclick = () => { state.talk = {}; openDutyEditor({ ...fe.args, restore: fe.ed }); };
  showTalkRecent();
  $('#tk-next').onclick = async (e) => {
    let url = $('#tk-url').value.trim();
    if (url && !/^https?:\/\//i.test(url)) url = `https://${url}`;
    Object.assign(t, { goal: $('#tk-goal').value.trim(), url, name: $('#sf-name')?.value.trim() || '',
      avatar: $('#sm-body input[name=ava]:checked')?.value,
      opts: fe ? {} : { confirm_daily: $('#sf-daily').checked, ask_each_time: $('#sf-each').checked } });
    if (t.goal.length < 5) { toast('업무를 조금 더 자세히 설명해 주세요', 'bad'); return; }
    if (!/^https?:\/\/\S+$/.test(t.url)) { toast('시작 사이트 주소를 넣어 주세요 (https://...)', 'bad'); return; }
    const btn = e.currentTarget;   // await 뒤에는 e.currentTarget이 비므로 미리 잡아 둔다
    btn.classList.add('loading'); btn.disabled = true;
    try { t.clar = await api('/api/talk/clarify', { body: { goal: t.goal, url: t.url } }); talkAsk(); }
    catch (err) { toast(err.message, 'bad'); btn.classList.remove('loading'); btn.disabled = false; }
  };
}

// 지난 첫 근무 결과 다시 보기 (창을 닫거나 새로고침해도 원인·대체 방안을 볼 수 있게)
async function showTalkRecent() {
  const box = $('#tk-recent');
  if (!box) return;
  let list = [];
  try { list = await api('/api/talk/recent'); } catch { return; }
  if (!list.length || !$('#tk-recent')) return;
  const mark = { done: '✅', partial: '🟡', blocked: '⛔', needs_login: '🔐', needs_human: '🙋' };
  box.innerHTML = `<details class="tk-draft"><summary>🕘 지난 첫 근무 결과 다시 보기 (${list.length})</summary><ul class="tk-recent">
    ${list.map((r) => `<li><a href="#" data-run="${esc(r.run)}">${mark[r.status] || '⚠️'} ${esc(r.time)} · ${esc(r.goal)}</a></li>`).join('')}</ul></details>`;
  $$('#tk-recent [data-run]').forEach((a) => (a.onclick = async (e) => {
    e.preventDefault();
    try {
      const o = await api(`/api/talk/recent/${encodeURIComponent(a.dataset.run)}`);
      const t = state.talk;
      Object.assign(t, { goal: o.goal, url: o.start_url, out: o,
        plan: t.plan || { goal: o.goal, title: String(o.goal || '새 업무').slice(0, 20) }, prevRuns: o.prev_runs || [] });
      t.plan.goal = o.goal;
      talkResult();
    } catch (err) { toast(err.message, 'bad'); }
  }));
}

function talkAsk() {
  const t = state.talk, c = t.clar;
  openStaffModal('👤 AI 직원 고용 · 되묻기', `${talkProgress(1)}
    <div class="sm-note"><b>🤖 이렇게 이해했습니다</b><br>${esc(c.understood)}</div>
    ${c.questions.length ? c.questions.map((q) => `
      <div class="tk-q" data-q="${esc(q.id)}"><b>${esc(q.question)}</b>
        <div class="tk-choices">${q.choices.map((ch) => `<label><input type="radio" name="${esc(q.id)}" value="${esc(ch)}" ${ch === q.default ? 'checked' : ''}><span>${esc(ch)}</span></label>`).join('')}
          <label class="tk-own"><input type="radio" name="${esc(q.id)}" value="__own"><span>직접 입력</span></label></div>
        <input class="tk-own-text" placeholder="직접 입력" hidden></div>`).join('')
      : '<p class="hint">더 물어볼 것이 없습니다. 바로 계획을 만들겠습니다.</p>'}
    ${c.draft_steps.length ? `<details class="tk-draft"><summary>AI가 생각한 처리 순서 (초안)</summary><ol>${c.draft_steps.map((s) => `<li>${esc(s)}</li>`).join('')}</ol></details>` : ''}
    <div class="actions"><button class="ghost" id="tk-back">← 설명 고치기</button><button class="primary" id="tk-plan">📝 계획 만들기</button></div>`);
  $$('#sm-body .tk-q').forEach((box) => $$('input[type=radio]', box).forEach((r) => (r.onchange = () => {
    const own = $('.tk-own-text', box); own.hidden = r.value !== '__own'; if (!own.hidden) own.focus();
  })));
  $('#tk-back').onclick = () => openTalkHire(true);
  $('#tk-plan').onclick = async (e) => {
    t.answers = c.questions.map((q) => {
      const box = $(`#sm-body .tk-q[data-q="${CSS.escape(q.id)}"]`);
      const v = $('input[type=radio]:checked', box)?.value;
      return { question: q.question, answer: v === '__own' ? $('.tk-own-text', box).value.trim() : v || q.default };
    });
    const btn = e.currentTarget;
    btn.classList.add('loading'); btn.disabled = true;
    try { t.plan = await api('/api/talk/plan', { body: { goal: t.goal, url: t.url, answers: t.answers } }); talkPlan(); }
    catch (err) { toast(err.message, 'bad'); btn.classList.remove('loading'); btn.disabled = false; }
  };
}

function talkPlan() {
  const t = state.talk, p = t.plan;
  openStaffModal('👤 AI 직원 고용 · 계획 결재', `${talkProgress(2)}
    <div class="sc-box approve"><b>📝 결재 요청: ${esc(p.title)}</b>
      <p class="hint" style="margin:6px 0">시작 사이트: ${esc(t.url)}</p>
      <ol class="tk-plan">${p.steps.map((s) => `<li>${esc(s)}</li>`).join('')}</ol>
      ${p.result ? `<p><b>결과물:</b> ${esc(p.result)}</p>` : ''}
      ${p.caution ? `<p class="c-warn">⚠ ${esc(p.caution)}</p>` : ''}</div>
    <label>AI 직원에게 줄 업무 지시문 <small>기준 수치가 맞는지 확인하고, 필요하면 고치세요</small>
      <textarea id="tk-goal2" rows="4">${esc(p.goal)}</textarea></label>
    <p class="sm-note">보통 1~3분 걸립니다. 이 창을 닫지 마세요.</p>
    <div class="actions"><button class="ghost" id="tk-back">← 되묻기로</button><button class="primary" id="tk-go">✔ 승인하고 첫 근무 시작</button></div>`);
  $('#tk-back').onclick = talkAsk;
  $('#tk-go').onclick = () => { p.goal = $('#tk-goal2').value.trim() || p.goal; t.prevRuns = []; talkWork(); };   // 새 계획: 시도 횟수 처음부터
}

async function talkWork(loginInfo = null) {
  const t = state.talk;
  openStaffModal('👤 AI 직원 고용 · 첫 근무', `${talkProgress(3)}
    <div class="tk-work"><div class="tk-ava">${t.avatar || '🤖'}</div><div><b>${esc(t.name || 'AI 직원')}</b>이(가) 업무를 해 보는 중입니다…<br><small class="hint">AI가 화면을 보고 한 단계씩 진행합니다</small></div></div>
    <pre class="log tk-log" id="tk-log"></pre>`);
  let job;
  try {
    const { id } = await api('/api/jobs', { body: { kind: 'agent', goal: t.plan.goal, url: t.url, login: loginInfo, prev_runs: t.prevRuns || [] } });
    while (true) {
      await sleep(1000);
      job = await api(`/api/jobs/${id}`);
      const log = $('#tk-log');
      if (!log) return;   // 창을 닫았으면 그만 (작업은 계속되고 기록은 runs/에 남음)
      log.textContent = job.log.filter((l) => !l.startsWith('[llm]')).join('\n');
      log.scrollTop = log.scrollHeight;
      if (job.status !== 'running') break;
    }
  } catch (e) {   // 시작하지 못함: 계획 화면(있으면) 또는 지난 결과 화면으로 돌아감
    toast(e.message, 'bad');
    return (t.plan && t.plan.steps) ? talkPlan() : (t.out ? talkResult() : openTalkHire(true));
  }
  t.out = job.result;
  talkResult();
}

function talkResult() {
  const t = state.talk, o = t.out || {};
  const run = (o.run_dir || '').split(/[\\/]/).pop();
  const ok = o.status === 'done';
  const calcs = (o.steps || []).filter((s) => s.action === '계산');
  openStaffModal(`👤 AI 직원 고용 · ${ok ? '결과 확인' : '첫 근무 결과'}`, `${talkProgress(4)}
    <div class="sc-box report ${ok ? 'done' : 'stopped'}"><b>${ok ? '✅ 첫 근무를 마쳤습니다' : o.status === 'needs_login' ? '🔐 로그인이 필요합니다'
      : o.status === 'needs_human' ? '🙋 사람의 도움이 필요합니다' : o.status === 'blocked' ? '⛔ 안전 규칙으로 멈췄습니다'
      : o.status === 'partial' ? '🟡 목표를 다 이루지 못했습니다' : '⚠️ 끝까지 하지 못했습니다'}</b>
      <p>${esc(o.message || '결과를 받지 못했습니다.')}</p>
      ${o.ai_calls != null ? `<p class="sm-note">${(o.attempt || 1) > 1 ? `같은 업무 ${o.attempt}번째 시도 · ` : ''}이번 AI 호출 ${o.ai_calls}번${(o.attempt || 1) > 1 ? ` · 이 업무 합계 ${o.ai_calls_total || o.ai_calls}번` : ''}</p>` : ''}
      ${(o.checklist || []).length ? `<ul class="tk-check">${o.checklist.map((c) => `<li>${c.done === true ? '✅' : '❌'} <b>${esc(c.condition)}</b>${c.how ? ` — ${esc(c.how)}` : ''}</li>`).join('')}</ul>` : ''}
      ${(o.outputs || []).length ? `<p class="sc-files">📎 ${o.outputs.map((f) => runFile(run, f)).join(', ')}</p>` : ''}</div>
    ${ok ? '' : stopAdvice(o.advice)}
    ${ok ? '' : stopDetail(o.detail)}
    ${o.status === 'needs_login' ? `<div class="login-box"><b>🔐 ${esc(o.login_domain || '')} 로그인 정보</b>
      <div class="form-grid"><label>아이디<input id="tl-user" autocomplete="off"></label><label>비밀번호<input id="tl-pw" type="password" autocomplete="off"></label></div>
      <label class="check"><input type="checkbox" id="tl-save"> 이 PC에 저장 (Windows 자격 증명 관리자 · 다음 근무부터 입력 안 함)</label>
      <small class="hint">비밀번호는 AI에게 보내지 않고, AI가 고른 로그인 칸에 프로그램이 직접 넣습니다. 저장하지 않으면 이번 근무에만 씁니다.</small>
      <div class="actions"><button class="primary sm" id="tl-go">🔐 로그인 정보로 다시 시도</button></div></div>` : ''}
    ${['needs_login', 'needs_human'].includes(o.status) ? `<p class="sm-note">휴대폰·앱 인증, 간편인증, QR 로그인이면 <b>직접 로그인</b>해 주세요. 한 번 로그인하면 이 사이트의 AI 직원은 로그인된 상태로 근무합니다.
      <button class="sm" id="tl-window">🔑 로그인 창 열기</button></p>` : ''}
    ${calcs.length ? `<div class="sm-note"><b>🧮 계산 방법 (팀장 확인)</b><ul>${calcs.flatMap((s) => s.calc.describe || []).map((d) => `<li>${esc(d)}</li>`).join('')}</ul></div>` : ''}
    ${(o.steps || []).length ? `<details class="tk-draft" ${ok ? '' : 'open'}><summary>한 일 ${o.steps.length}단계 (매크로로 저장될 순서)</summary><ol>${o.steps.map((s) => `<li>${tag(s.action, 'blue')} ${esc(s.description || s.target)}</li>`).join('')}</ol></details>` : ''}
    ${run ? `<details class="tk-draft"><summary>마지막 화면</summary><img class="fail-shot" src="/files/runs/${encodeURIComponent(run)}/last.jpg" alt="마지막 화면"></details>` : ''}
    <div class="actions">
      <button class="ghost" id="tk-retry">↩ 설명 보완해서 다시</button>
      ${ok ? (t.forEditor ? '<button class="primary" id="tk-hire">📥 이 업무를 업무 묶음에 넣기</button>' : '<button class="primary" id="tk-hire">👤 이대로 고용 (검증 완료)</button>')
    : '<button class="primary" id="tk-again">↻ 같은 계획으로 다시 시도</button>'}
    </div>
    ${ok ? `<p class="hint">${t.forEditor ? '지금 한 과정이 개별 업무(매크로)·매뉴얼로 저장되어 업무 묶음의 빈 단계에 들어갑니다.'
    : '고용하면 지금 한 과정이 매크로·매뉴얼로 저장되고, 다음 근무부터는 AI 없이 같은 방법으로 빠르게 일합니다.'}</p>` : ''}`);
  $('#tk-retry').onclick = () => openTalkHire(true);
  if ($('#tl-go')) $('#tl-go').onclick = () => {
    const user = $('#tl-user').value.trim(), password = $('#tl-pw').value;
    if (!user || !password) { toast('아이디와 비밀번호를 넣어 주세요', 'bad'); return; }
    talkWork({ user, password, save: $('#tl-save').checked, domain: o.login_domain });
  };
  if ($('#tl-window')) $('#tl-window').onclick = async () => { if (await openLoginWindow(t.url)) talkWork(); };
  bindViewAllow(() => talkResult());
  if ($('#tk-rerun')) $('#tk-rerun').onclick = () => {   // 제안한 지시문으로 바로 다시 근무
    const g = $('#tk-next-goal').value.trim();
    if (g.length < 5) { toast('지시문을 넣어 주세요', 'bad'); return; }
    if (!retryConfirm(o)) return;
    t.plan = { ...(t.plan || {}), goal: g, title: (t.plan && t.plan.title) || g.slice(0, 20) };
    nextAttempt(t, o);
    talkWork();
  };
  if (!ok) { $('#tk-again').onclick = () => { if (retryConfirm(o)) { nextAttempt(t, o); talkWork(); } }; return; }
  $('#tk-hire').onclick = async (e) => {
    const btn = e.currentTarget;
    btn.classList.add('loading'); btn.disabled = true;
    if (t.forEditor) {   // 업무 묶음의 빈 단계 채우기: 업무만 저장하고 조립 편집기로 돌아감
      try {
        const m = await api('/api/talk/save', { body: { run_dir: o.run_dir, plan: t.plan } });
        const fe = t.forEditor;
        const st = fe.ed.steps[fe.i];
        if (st) { st.macro = m.id; delete st.missing; }
        state.talk = {};
        toast(`개별 업무 '${m.name}'을(를) 만들어 업무 묶음에 넣었습니다`, 'ok');
        openDutyEditor({ ...fe.args, restore: fe.ed, newMacro: m });
      } catch (err) { toast(err.message, 'bad'); btn.classList.remove('loading'); btn.disabled = false; }
      return;
    }
    try {
      const s = await api('/api/talk/hire', { body: { run_dir: o.run_dir, plan: t.plan, name: t.name || t.plan.title + ' 담당',
        avatar: t.avatar, role: t.plan.title, ...(t.opts || {}) } });
      closeStaffModal();
      toast(`${s.avatar} ${s.name} 직원을 고용했습니다 (검증 완료)`, 'ok');
      showTab('staff'); confetti();
    } catch (err) { toast(err.message, 'bad'); btn.classList.remove('loading'); btn.disabled = false; }
  };
}

// AI 직원이 끝내지 못했을 때: 원인 · 해낸 것 · 대체 방안 · 고친 업무 설명
// 같은 업무를 다시 시도: 이번 근무를 '앞선 시도'에 넣는다 (대안 분석이 같은 방법을 또 내지 않게, 횟수 세기)
function nextAttempt(t, o) {
  const run = (o.run_dir || '').split(/[\\/]/).pop();
  t.prevRuns = [...(o.prev_runs || t.prevRuns || []), ...(run ? [run] : [])].slice(-5);
}

// 다시 해도 안 될 것 같거나 여러 번 실패했으면 비용을 알리고 한 번 더 묻는다
function retryConfirm(o) {
  const a = o.advice || {};
  const n = (o.attempt || 1) + 1, total = o.ai_calls_total || o.ai_calls || 0;
  if (a.retry_ok === false || n > 3) {
    return confirm(`${a.retry_ok === false ? `다시 해도 같은 문제가 생길 가능성이 큽니다.\n${a.missing || ''}\n\n` : ''}`
      + `${n}번째 시도입니다. 지금까지 이 업무에 AI를 ${total}번 불렀고, 다시 하면 최대 40번 더 부릅니다 (비용 발생).\n그래도 다시 실행할까요?`);
  }
  return true;
}

function stopAdvice(a) {
  if (!a) return '';
  if (a.retry_ok === false && a.new_goal) {   // 다시 실행을 권하지 않음: 이유 + 할 수 있는 범위로 바꾼 지시문 (실행은 확인 후)
    return `<div class="sc-box stop-next no-retry"><b>🛑 이대로 다시 실행하는 것은 권하지 않습니다</b>
      ${a.cause ? `<p><b>원인:</b> ${esc(a.cause)}</p>` : ''}
      <p>${esc(a.missing || a.say || '')}</p>
      ${a.say && a.say !== a.missing ? `<p>${esc(a.say)}</p>` : ''}
      ${a.user_todo ? `<p class="c-warn">👉 팀장님이 먼저 할 일: ${esc(a.user_todo)}</p>` : ''}
      <details class="tk-draft"><summary>할 수 있는 부분만 하는 지시문 (필요하면 고쳐서 실행)</summary>
        <textarea id="tk-next-goal" rows="5">${esc(a.new_goal)}</textarea>
        <div class="actions"><button class="ghost" id="tk-rerun">그래도 다시 실행 (AI 비용 듦)</button></div></details></div>
      ${stopOptions(a)}`;
  }
  if (a.retry_ok === false) {
    return `<div class="sc-box stop-next no-retry"><b>🛑 다시 실행하지 마세요</b>
      ${a.cause ? `<p><b>원인:</b> ${esc(a.cause)}</p>` : ''}<p>${esc(a.say || a.missing || '')}</p>
      ${a.user_todo ? `<p class="c-warn">👉 팀장님이 먼저 할 일: ${esc(a.user_todo)}</p>` : ''}</div>${stopOptions(a)}`;
  }
  const next = a.new_goal ? `<div class="sc-box stop-next"><b>🛠 ${a.user_todo ? '이것만 해 주시면 바꿔서 다시 하겠습니다' : '이렇게 바꿔서 다시 하겠습니다'}</b>
      ${a.cause ? `<p><b>원인:</b> ${esc(a.cause)}</p>` : ''}
      <p>${esc(a.say || '아래 지시문으로 다시 하겠습니다.')}</p>
      ${a.user_todo ? `<p class="c-warn">👉 팀장님이 먼저 할 일: ${esc(a.user_todo)}</p>` : ''}
      <label>다시 실행할 지시문 <small>필요하면 고치세요</small><textarea id="tk-next-goal" rows="5">${esc(a.new_goal)}</textarea></label>
      ${(a.split_goals || []).length ? `<details class="tk-draft"><summary>나눠서 할 다음 단계 ${a.split_goals.length}개 (이번 단계가 성공한 뒤 따로 시키세요)</summary>
        <ol>${a.split_goals.map((g) => `<li>${esc(g)}</li>`).join('')}</ol></details>` : ''}
      <div class="actions"><button class="primary" id="tk-rerun">▶ 이대로 다시 실행</button></div></div>` : '';
  return `${next}${stopOptions(a, !a.new_goal)}`;
}

// 다른 방법 목록 (비용 여부 표시)
function stopOptions(a, open = true) {
  return `<details class="tk-draft stop-advice" ${open ? 'open' : ''}><summary>💡 ${a.new_goal ? '다른 방법' : '원인과 대체 방안'}</summary>
    ${!a.new_goal && a.cause ? `<p>${esc(a.cause)}</p>` : ''}
    ${(a.progress || []).length ? `<p class="sm-note">이번에 해낸 것: ${a.progress.map(esc).join(' · ')}</p>` : ''}
    <ol>${(a.options || []).map((x) => `<li><b>${esc(x.title)}</b> <span class="tag ${x.cost === '추가 비용 없음' ? 'ok' : 'warn'}">${esc(x.cost)}</span><br>${esc(x.how)}</li>`).join('')}</ol></details>`;
}

// AI 직원이 멈춘 이유 자세히: 어디서 · 무엇을 하려다 · 왜 · 다음에 할 일
function stopDetail(d) {
  if (!d) return '';
  const l = d.last || {};
  const row = (k, v) => (v ? `<tr><th>${k}</th><td>${esc(v)}</td></tr>` : '');
  const blocked = (d.blocked || []).map((b) => `<li><b>${esc(b.target || '')}</b><br><small>${esc(b.why || '')}</small>`
    + (b.thought ? `<br><small class="muted">AI 생각: ${esc(b.thought)}</small>` : '') + '</li>').join('');
  const allow = (d.view_domains || []).map((v) => `<p class="sm-note">🔓 <b>${esc(v.domain)}</b> 조회 화면 허용: ${v.allowed ? '<b>켜짐</b>' : '꺼짐'}
    <button class="sm ${v.allowed ? 'ghost' : ''}" data-view-allow="${esc(v.domain)}" data-on="${v.allowed ? '' : '1'}">${v.allowed ? '허용 끄기' : '이 사이트 조회 화면 허용'}</button><br>
    <small class="hint">주소에 order 등이 들어가도 조회용인 화면으로 가기·탭 누르기만 허용합니다. 매수·매도·주문하기·확인·다음 단추와 값 입력은 계속 막습니다.</small></p>`).join('');
  return `<details class="tk-draft stop-detail" open><summary>🔎 왜 멈췄나요</summary>
    ${d.hint ? `<p><b>${esc(d.hint)}</b></p>` : ''}
    <table class="kv">${row('멈춘 화면', [d.title, d.url].filter(Boolean).join(' · '))}
      ${row('하려던 동작', [l.action, l.target ? `'${l.target}'` : '', l.value].filter(Boolean).join(' '))}
      ${row('AI 생각', l.thought)}${row('오류 내용', d.error)}${row('AI 판단 횟수', d.turns ? `${d.turns}번` : '')}</table>
    ${blocked ? `<p><b>⛔ 안전 규칙에 막힌 동작</b></p><ol>${blocked}</ol>` : ''}
    ${allow}
    ${(d.recent || []).length ? `<details><summary>직전에 한 일 ${d.recent.length}개</summary><ol class="mono-list">${d.recent.map((h) => `<li>${esc(h.replace(/^\d+\.\s*/, ''))}</li>`).join('')}</ol></details>` : ''}
  </details>`;
}

// '조회 화면 허용' 단추 (멈춘 이유 상자 안) — 바꾼 뒤 redraw로 다시 그림
function bindViewAllow(redraw) {
  document.querySelectorAll('[data-view-allow]').forEach((btn) => {
    btn.onclick = async () => {
      const domain = btn.dataset.viewAllow, on = !!btn.dataset.on;
      if (on && !confirm(`${domain} 의 조회 화면(주소에 order 등이 있어도)을 AI가 열어 보도록 허용할까요?\n매수·매도·주문하기·확인 단추와 값 입력은 계속 막힙니다.`)) return;
      try {
        const r = await api('/api/safety/view', { body: { domain, on } });
        const t = state.talk && state.talk.out;
        ((t && t.detail && t.detail.view_domains) || []).forEach((v) => { v.allowed = r.domains.includes(v.domain); });
        toast(on ? `${domain} 조회 화면을 허용했습니다. [같은 계획으로 다시 시도]를 누르세요` : `${domain} 조회 화면 허용을 껐습니다`, 'ok');
        redraw();
      } catch (e) { toast(e.message, 'bad'); }
    };
  });
}

// ---------------- 로그인 (A: 로그인 기억 창 / B: 아이디·비밀번호)
// 업무 지시 창의 로그인 칸: 저장돼 있으면 입력 없이, 아니면 입력 + '이 PC에 저장' 선택
function loginFields(vars) {
  const lv = vars.filter((v) => v.type === 'login');
  if (!lv.length) return '';
  const dom = lv[0].domain;
  if (lv.every((v) => v.saved)) {
    return `<p class="sm-note">🔐 <b>${esc(dom)}</b> 로그인 정보가 이 PC(Windows 자격 증명 관리자)에 저장되어 있어 따로 입력하지 않습니다.
      <a href="#" id="lg-forget">저장한 정보 지우기</a></p>`;
  }
  return `<div class="login-box"><b>🔐 ${esc(dom)} 로그인</b>
    <div class="form-grid"><label>아이디<input data-av="아이디" autocomplete="off"></label>
      <label>비밀번호<input data-av="비밀번호" type="password" autocomplete="off"></label></div>
    <label class="check"><input type="checkbox" id="lg-save"> 이 PC에 저장 (Windows 자격 증명 관리자 · 다음부터 입력 안 함)</label>
    <small class="hint">저장하지 않으면 이번 근무에만 쓰고 지웁니다. 비밀번호는 AI에게 보내지 않습니다.</small></div>`;
}
document.addEventListener('click', async (e) => {
  if (e.target.id !== 'lg-forget') return;
  e.preventDefault();
  const dom = $('#sm-body .sm-note b')?.textContent;
  await api('/api/login/forget', { body: { domain: dom } }).catch(() => {});
  toast(`${dom} 로그인 정보를 지웠습니다`, 'info');
  closeStaffModal();
});

async function openLoginWindow(url) {
  toast('로그인 창을 엽니다. 직접 로그인(앱 인증 등)한 뒤 그 창을 닫으면 기억합니다', 'info');
  try {
    const { id } = await api('/api/jobs', { body: { kind: 'login', url } });
    while (true) {
      await sleep(1500);
      const job = await api(`/api/jobs/${id}`);
      if (job.status !== 'running') {
        toast(job.status === 'done' ? '로그인을 기억했습니다. 이 사이트의 AI 직원은 로그인된 상태로 근무합니다' : '로그인 창을 열지 못했습니다', job.status === 'done' ? 'ok' : 'bad');
        return job.status === 'done';
      }
    }
  } catch (e) { toast(e.message, 'bad'); return false; }
}

async function openStaffManual(s, did) {
  try {
    const { html } = await api(`/api/staff/${s.id}/manual${did ? `?duty=${encodeURIComponent(did)}` : ''}`);
    openStaffModal(`📘 ${s.avatar} ${s.name} 업무 매뉴얼`, `<div class="manual-view staff-manual">${html}</div>`);
  } catch (e) { toast(e.message, 'bad'); }
}

$('#staff-hire').onclick = () => openHire();
$('#staff-hire2').onclick = () => openHire();
$('#hire-from-run').onclick = () => openHire($('#macro-select').value);

function bindGoTabs(root = document) {
  $$('[data-go-tab]', root).forEach((b) => (b.onclick = (e) => { e.preventDefault(); closeStaffModal(); showTab(b.dataset.goTab); }));
}
bindGoTabs();

// ---------------- ⏰ 예약 근무: 매일·평일·매주·매달 정해진 시각에 기본값으로 업무 지시 (결재 방식은 직원 설정대로)
function openSchedule(s, did) {
  const d = s.duties.find((x) => x.id === did);
  const sc = d.schedule?.on ? d.schedule : { on: false, kind: 'weekdays', time: '09:00', days: [0], day: 1 };
  const af = d.after?.on ? d.after : { on: false, staff: [] };
  const others = state.staff.list.filter((x) => x.id !== s.id);
  openStaffModal(`⏰ ${s.avatar} ${s.name} · ${d.name} 언제 근무할까요`, `
    <label class="opt"><input type="checkbox" id="sc-on" ${sc.on ? 'checked' : ''}><span><b>정해진 시각에 자동으로 근무 지시</b>
      <small>관리 프로그램이 켜져 있을 때만 동작합니다. 꺼져 있다가 켜지면 그날 시각이 지난 근무를 바로 지시합니다.</small></span></label>
    <div class="form-grid">
      <label>반복<select id="sc-kind">${[['daily', '매일'], ['weekdays', '평일 (월~금)'], ['weekly', '매주 (요일 고르기)'], ['monthly', '매달 (날짜 고르기)']]
        .map(([v, l]) => `<option value="${v}" ${v === sc.kind ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
      <label>시각<input id="sc-time" type="time" value="${esc(sc.time)}"></label>
    </div>
    <div id="sc-week" class="sc-week" ${sc.kind === 'weekly' ? '' : 'hidden'}>${[...WEEKK].map((w, i) =>
      `<label><input type="checkbox" value="${i}" ${(sc.days || []).includes(i) ? 'checked' : ''}><span>${w}</span></label>`).join('')}</div>
    <label id="sc-day-box" ${sc.kind === 'monthly' ? '' : 'hidden'}>날짜 <small>31처럼 그달에 없는 날이면 마지막 날에</small><input id="sc-day" type="number" min="1" max="31" value="${esc(sc.day || 1)}"></label>
    <p class="sm-note">예약 시각이 되면 <b>지시 창의 기본값</b>(날짜 규칙·녹화 때 파일 등)으로 지시합니다.
      ${s.confirm_daily !== false || !d.verified ? '이 직원은 <b>"오늘 수행할까요?" 결재</b>를 올립니다.' : '이 직원은 결재 없이 <b>바로 근무</b>합니다.'}
      매번 입력하는 값(비밀번호 등)이 있으면 근무하지 못하고 알려 드립니다 (로그인 정보는 저장해 두면 됨).</p>
    <label class="opt"><input type="checkbox" id="af-on" ${af.on ? 'checked' : ''}><span><b>🔗 다른 직원이 근무를 마치면 이어서 근무</b>
      <small>고른 직원이 <b>모두</b> 근무를 완료하면 이 업무 묶음을 지시합니다. 켠 뒤에 끝난 근무부터 셉니다.</small></span></label>
    <div id="af-box" class="af-list" ${af.on ? '' : 'hidden'}>${others.map((x) => `<label class="ed-chk"><input type="checkbox" value="${esc(x.id)}" ${(af.staff || []).includes(x.id) ? 'checked' : ''}>${x.avatar} ${esc(x.name)}</label>`).join('') || '<span class="hint">다른 직원이 없습니다</span>'}
      <p class="hint">예: 정리 담당은 1·2·3을 모두 고르세요. 1·2·3은 각자 예약 시각만 정하면 동시에 근무하고, 셋 다 끝나면 정리 담당이 시작합니다 (Excel·로그인이 필요한 같은 사이트는 차례로).</p></div>
    <div class="actions"><span class="spacer"></span><button class="primary" id="sc-save">저장</button></div>`);
  $('#af-on').onchange = (e) => { $('#af-box').hidden = !e.target.checked; };
  $('#sc-kind').onchange = (e) => { $('#sc-week').hidden = e.target.value !== 'weekly'; $('#sc-day-box').hidden = e.target.value !== 'monthly'; };
  $('#sc-save').onclick = async () => {
    const schedule = { on: $('#sc-on').checked, kind: $('#sc-kind').value, time: $('#sc-time').value,
      days: $$('#sc-week input:checked').map((c) => +c.value), day: +$('#sc-day').value };
    try {
      await api(`/api/staff/${s.id}/duties/${encodeURIComponent(did)}/schedule`, { method: 'PUT', body: { schedule } });
      const after = { on: $('#af-on').checked, staff: $$('#af-box input:checked').map((c) => c.value) };
      await api(`/api/staff/${s.id}/duties/${encodeURIComponent(did)}/after`, { method: 'PUT', body: { after } });
      closeStaffModal();
      const names = after.staff.map((id) => (others.find((x) => x.id === id) || {}).name).filter(Boolean).join('·');
      toast([schedule.on ? `예약: ${scheduleText(schedule)}` : '', after.on ? `🔗 ${names} 근무가 끝나면 이어서` : ''].filter(Boolean).join(' / ') || '자동 근무를 껐습니다', 'ok');
      loadStaff();
    } catch (e) { toast(e.message, 'bad'); }
  };
}

// ---------------- 💬 말로 지시: 팀장의 말 → AI가 업무 묶음·값을 골라 지시 창에 미리 채움 (결재는 팀장이 확인 후 올림)
function openTalkAssign(s, keepText = '') {
  const ex = s.duties.slice(0, 2).map((d) => `"${d.name}, 이번 달 것으로 해 줘"`).join(' · ');
  openStaffModal(`💬 ${s.avatar} ${s.name}에게 말로 지시`, `
    <p class="hint">맡은 업무: ${s.duties.map((d) => `<b>${esc(d.name)}</b>`).join(', ')}</p>
    <label>무슨 일을 시킬까요?<textarea id="ta-text" rows="3" placeholder="예: ${esc(ex)}">${esc(keepText)}</textarea></label>
    <p class="sm-note">AI가 지시 창을 미리 채워 드립니다. 확인 후 결재를 올리세요.</p>
    <div class="actions"><span class="spacer"></span><button class="primary" id="ta-go" ${state.hasKey ? '' : 'disabled'}>🤖 AI가 정리하기</button></div>`);
  $('#ta-text').focus();
  $('#ta-text').onkeydown = (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) $('#ta-go').click(); };
  $('#ta-go').onclick = async (e) => {
    const text = $('#ta-text').value.trim();
    if (text.length < 2) { toast('무엇을 시킬지 적어 주세요', 'bad'); return; }
    const b = e.currentTarget; b.classList.add('loading'); b.disabled = true;
    try {
      const r = await api(`/api/staff/${s.id}/interpret`, { body: { text } });
      if (!r.duty) {
        toast(r.message || '맞는 업무 묶음을 찾지 못했습니다', 'bad');
        b.classList.remove('loading'); b.disabled = false;
        return;
      }
      openAssign(s, r.duty, { ...r, text });
    } catch (err) { toast(err.message, 'bad'); b.classList.remove('loading'); b.disabled = false; }
  };
}

// ---------------- 📋 업무 지시: 업무 묶음의 개별 업무마다 값 정하기 (앞 단계 결과로 채워지는 입력 파일은 자동)
async function openAssign(s, did, prefill = null) {
  did = did || s.duties[0]?.id;
  let f;
  try { f = await api(`/api/staff/${s.id}/duties/${encodeURIComponent(did)}/form`); }
  catch (e) { toast(`업무 묶음을 열지 못했습니다: ${e.message}`, 'bad'); return; }
  const d = f.duty;
  const fileOpts = (v, files) => {
    const list = files.some((x) => x.path === v.default) || !v.default ? files : [{ path: v.default, name: `${v.default.split('/').pop()} (녹화 때 파일)`, match: null }, ...files];
    return list.map((x) => `<option value="${esc(x.path)}" ${x.path === v.default ? 'selected' : ''}>${x.match === true ? '✓ ' : x.match === false ? '✗ ' : ''}${esc(x.name)}</option>`).join('');
  };
  const approval = !d.verified ? '첫 근무라서 <b>팀장님 결재 후</b> 시작합니다.'
    : s.confirm_daily ? '<b>"오늘 수행할까요?"</b> 결재 후 시작합니다.' : '결재 없이 <b>바로 근무를 시작</b>합니다.';
  const runs = f.runs.map((r) => {
    const vars = r.variables.filter((v) => v.type !== 'login');
    const body = loginFields(r.variables) + (vars.length ? `<div class="var-grid">${vars.map((v) => v.type === 'file' ? `
        <label class="span-all">${esc(v.name)} <small>✓ = 녹화 때와 같은 양식</small><select data-av="${esc(v.name)}">${fileOpts(v, r.files)}</select></label>` : `
        <label>${esc(v.name)} <small>${esc(v.description || '')}</small>
          <input data-av="${esc(v.name)}" type="${v.secret ? 'password' : 'text'}" value="${v.secret ? '' : esc(v.default ?? '')}" placeholder="${v.secret ? '매번 입력 (저장 안 함)' : ''}"></label>`).join('')}</div>` : '');
    return body ? `<fieldset class="as-step" data-step="${esc(r.step)}"><legend>▶ ${esc(r.name)} <small>${r.kind === 'excel' ? '📊' : '🌐'} ${r.steps}단계</small></legend>${body}</fieldset>` : '';
  }).join('');
  openStaffModal(`📋 ${s.avatar} ${s.name}에게 업무 지시`, `
    ${prefill ? `<div class="ta-ai"><b>🤖 말씀을 이렇게 정리했습니다</b> <small>"${esc(prefill.text)}"</small>
      ${prefill.message ? `<p>${esc(prefill.message)}</p>` : ''}
      ${(prefill.unclear || []).length ? `<ul class="ed-notes">${prefill.unclear.map((u) => `<li>${esc(u)}</li>`).join('')}</ul>` : ''}
      <small class="hint">AI가 채운 값은 <span class="ai-filled-chip">노란색</span>으로 표시됩니다. 확인하고 고쳐 주세요.
        <a href="#" id="ta-redo">← 다시 말하기</a></small></div>` : ''}
    <p class="hint">업무 묶음: <b>${esc(d.name)}</b></p>
    ${stepChain(d.steps)}
    <label>무슨 일인가요? <small>보고·기록에 남습니다</small><input id="as-note" maxlength="100" placeholder="예: 이번 주 비교 보고"></label>
    ${runs || '<p class="hint">따로 정할 값이 없는 업무 묶음입니다.</p>'}
    <p class="sm-note">${approval} 직원은 <b>창 없이(숨김)</b> 근무하고, 개별 업무가 실패하면 멈추고 묻고, 끝나면 보고합니다.</p>
    <div class="actions"><button class="primary" id="as-go">${!d.verified || s.confirm_daily ? '📝 결재 올리기' : '▶ 바로 근무 시작'}</button></div>`);
  if (prefill) {   // AI가 정리한 값 미리 채우기
    $('#as-note').value = prefill.note || '';
    Object.entries(prefill.values || {}).forEach(([stid, kv]) => {
      const fs = $(`#sm-body fieldset[data-step="${CSS.escape(stid)}"]`);
      if (!fs) return;
      Object.entries(kv).forEach(([k, v]) => {
        const el = $(`[data-av="${CSS.escape(k)}"]`, fs);
        if (!el) return;
        if (el.tagName === 'SELECT' && ![...el.options].some((o) => o.value === v)) {
          el.insertAdjacentHTML('afterbegin', `<option value="${esc(v)}">${esc(v.split('/').pop())}</option>`);
        }
        el.value = v;
        el.classList.add('ai-filled');
        el.addEventListener('input', () => el.classList.remove('ai-filled'), { once: true });
      });
    });
    $('#ta-redo').onclick = (e) => { e.preventDefault(); openTalkAssign(s, prefill.text); };
  }
  $('#as-go').onclick = async () => {
    const values = {};
    $$('#sm-body fieldset[data-step]').forEach((fs) => {
      values[fs.dataset.step] = {};
      $$('[data-av]', fs).forEach((i) => (values[fs.dataset.step][i.dataset.av] = i.value));
    });
    try {
      const r = await api(`/api/staff/${s.id}/assign`, { body: { duty: d.id, values, note: $('#as-note').value, save_login: $('#lg-save')?.checked } });
      closeStaffModal();
      toast(r.status === 'pending' ? `결재 요청이 올라왔습니다 — ${s.name} 카드에서 승인하세요` : `${s.avatar} ${s.name}: 근무를 시작합니다`, 'ok');
      loadStaff();
    } catch (e) { toast(e.message, 'bad'); }
  };
}

// AI 글(마크다운 일부: 제목·굵게·목록·구분선)을 안전하게 HTML로 — 먼저 esc 하고 나서 꾸밈만 붙인다
function mdLite(text) {
  const inl = (x) => esc(x).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>').replace(/`([^`]+)`/g, '<code>$1</code>');
  const out = [];
  let list = null;
  const close = () => { if (list) { out.push(`</${list}>`); list = null; } };
  const open = (t) => { if (list !== t) { close(); out.push(`<${t}>`); list = t; } };
  for (const raw of String(text || '').split('\n')) {
    const l = raw.replace(/\s+$/, '');
    let m;
    if (!l.trim()) { close(); continue; }
    if ((m = l.match(/^(#{1,6})\s+(.*)$/))) { close(); out.push(`<div class="md-h md-h${Math.min(m[1].length, 4)}">${inl(m[2])}</div>`); continue; }
    if (/^\s*([-*_])\1{2,}\s*$/.test(l)) { close(); out.push('<hr>'); continue; }
    if ((m = l.match(/^(\s*)[*-]\s+(.*)$/))) { open('ul'); out.push(`<li${m[1].length >= 2 ? ' class="sub"' : ''}>${inl(m[2])}</li>`); continue; }
    if ((m = l.match(/^\s*(\d+)[.)]\s+(.*)$/))) { open('ol'); out.push(`<li value="${m[1]}">${inl(m[2])}</li>`); continue; }
    close(); out.push(`<p>${inl(l)}</p>`);
  }
  close();
  return out.join('');
}

// 🔍 근무 결과의 AI 글 크게 보기
function openAiTexts(s, h) {
  const list = h?.ai_texts || [];
  if (!list.length) { toast('이 근무에는 AI가 쓴 글이 없습니다', 'info'); return; }
  openStaffModal(`🤖 ${s.avatar} ${s.name} · ${h.duty || ''} (${h.at.replace('T', ' ').slice(5, 16)})`,
    list.map((a) => `<div class="ai-full"><div class="sc-ai-head">🤖 <b>${esc(a.name)}</b> <small>AI 작성 · 앞 단계 결과의 숫자만 근거, 추측은 (추정)</small></div>
      <div class="md">${mdLite(a.text)}</div></div>`).join('')
    + `${(h.files || []).length ? `<p class="sc-files">📎 ${h.files.map(relFile).join(', ')}</p>` : ''}
    <div class="actions"><button class="ghost sm" id="ai-copy">📋 글 복사</button><span class="spacer"></span></div>`);
  $('#ai-copy').onclick = async () => {
    try { await navigator.clipboard.writeText(list.map((a) => a.text).join('\n\n')); toast('AI 글을 복사했습니다', 'ok'); }
    catch (e) { toast('복사하지 못했습니다', 'bad'); }
  };
}

// ---------------- ✏ 이름 바꾸기: 직원 이름 + 업무 묶음 이름 (단계는 그대로 → 다시 결재 받지 않음)
function openStaffRename(s) {
  openStaffModal(`✏️ ${s.avatar} ${s.name} 이름 바꾸기`, `
    <label>직원 이름<input id="rn-name" maxlength="20" value="${esc(s.name)}"></label>
    ${s.duties.length ? `<div class="vlabel">업무 묶음 이름</div>${s.duties.map((d) =>
      `<label class="rn-duty"><input data-did="${esc(d.id)}" maxlength="40" value="${esc(d.name)}"></label>`).join('')}` : ''}
    <p class="hint">이름만 바뀝니다. 업무 단계·검증·예약·기록은 그대로이고, 다른 직원의 '결과 받기'·'이어서 근무' 연결도 유지됩니다.</p>
    <div class="actions"><span class="spacer"></span><button class="primary" id="rn-save">저장</button></div>`);
  const inp = $('#rn-name'); inp.focus(); inp.select();
  const save = async () => {
    const name = inp.value.trim();
    if (!name) { toast('직원 이름을 넣어 주세요', 'bad'); inp.focus(); return; }
    const duty_names = Object.fromEntries($$('#sm-body .rn-duty input').map((x) => [x.dataset.did, x.value.trim()]).filter(([, v]) => v));
    try {
      await api(`/api/staff/${s.id}/settings`, { body: { name, duty_names } });
      closeStaffModal(); toast(`이름을 바꿨습니다: ${name}`, 'ok'); loadStaff();
    } catch (e) { toast(e.message, 'bad'); }
  };
  $('#rn-save').onclick = save;
  $$('#sm-body input').forEach((x) => (x.onkeydown = (e) => { if (e.key === 'Enter') save(); }));
}

// ---------------- ⚙ 설정: 이름·얼굴·결재 방식 + 담당 업무 묶음 관리 + 해고
function openStaffSettings(s) {
  openStaffModal(`⚙ ${s.avatar} ${s.name} 설정`, `
    <div class="form-grid">
      <label>직원 이름<input id="ss-name" maxlength="20" value="${esc(s.name)}"></label>
      <label>하는 일 메모<input id="ss-role" maxlength="80" value="${esc(s.role || '')}"></label>
    </div>
    <div class="vlabel">얼굴</div>${avatarPicker(s.avatar)}
    ${staffOptions(s)}
    <div class="vlabel">담당 업무 묶음 <small class="hint">단계를 고치면 다시 첫 근무 결재를 받습니다</small></div>
    <ul class="ss-duties">${s.duties.map((d) => `<li><b>${esc(d.name)}</b><small>${d.steps.map((x) => STEP_ICON[x.type]).join(' → ')} · ${d.verified ? '✔ 검증' : '🎓 첫 근무 전'}</small>
      <button class="ghost xs" data-ed="${esc(d.id)}">✏ 고치기</button><button class="ghost xs danger" data-rm="${esc(d.id)}">✕ 빼기</button></li>`).join('')}</ul>
    <button class="ghost sm" id="ss-add">＋ 업무 묶음 추가</button>
    <p class="hint">고용일 ${esc(s.hired.slice(0, 10))}</p>
    <div class="actions"><button class="ghost danger" id="ss-fire">해고</button><span class="spacer"></span><button class="primary" id="ss-save">저장</button></div>`);
  $$('#sm-body [data-ed]').forEach((b) => (b.onclick = () => openDutyEditor({ staff: s, duty: s.duties.find((d) => d.id === b.dataset.ed) })));
  $$('#sm-body [data-rm]').forEach((b) => (b.onclick = async () => {
    if (!b.classList.contains('confirm')) { b.classList.add('confirm'); b.textContent = '정말 뺄까요? 한 번 더'; return; }
    try { await api(`/api/staff/${s.id}/duties/${encodeURIComponent(b.dataset.rm)}`, { method: 'DELETE' }); toast('업무 묶음을 뺐습니다 (개별 업무 매크로는 남아 있습니다)', 'info'); await loadStaff(); openStaffSettings(state.staff.list.find((x) => x.id === s.id)); }
    catch (e) { toast(e.message, 'bad'); }
  }));
  $('#ss-add').onclick = () => openDutyEditor({ staff: s });
  $('#ss-save').onclick = async () => {
    try {
      await api(`/api/staff/${s.id}/settings`, { body: {
        name: $('#ss-name').value, role: $('#ss-role').value, avatar: $('#sm-body input[name=ava]:checked')?.value,
        confirm_daily: $('#sf-daily').checked, ask_each_time: $('#sf-each').checked } });
      closeStaffModal(); toast('설정을 저장했습니다', 'ok'); loadStaff();
    } catch (e) { toast(e.message, 'bad'); }
  };
  $('#ss-fire').onclick = (e) => {
    const b = e.currentTarget;
    if (!b.classList.contains('confirm')) {   // 한 번 더 눌러야 해고
      b.classList.add('confirm');
      b.textContent = '정말 해고할까요? (업무 기록은 보관됩니다) — 한 번 더 누르기';
      return;
    }
    api(`/api/staff/${s.id}/fire`, { body: {} })
      .then(() => { closeStaffModal(); toast(`${s.name} 직원을 해고했습니다. 맡던 업무 기록은 그대로 남아 있습니다`, 'info'); loadStaff(); })
      .catch((err) => toast(err.message, 'bad'));
  };
}

// 근무 시간 보기 좋게 (초 → "1분 20초")
const fmtSec = (n) => (n == null ? '-' : n < 60 ? `${n}초` : `${Math.floor(n / 60)}분${n % 60 ? ` ${n % 60}초` : ''}`);
const rateCls = (r) => (r == null ? '' : r >= 80 ? 'ok' : r >= 50 ? 'warn' : 'bad');

async function openStaffHistory(s, view = 'log', dutyFilter = '') {
  let full;
  try { full = await api(`/api/staff/${s.id}`); } catch (e) { toast(e.message, 'bad'); return; }
  const RES = { done: ['완료', 'ok'], partial: ['일부 빠짐', 'warn'], stopped: ['멈춤', 'bad'], failed: ['실패', 'bad'], rejected: ['반려', ''] };
  const st = full.stats, a = st.all;
  const dutyName = (id) => full.duties.find((d) => d.id === id)?.name;
  const hist = (full.history || []).filter((h) => !dutyFilter || h.duty_id === dutyFilter || (!h.duty_id && h.duty === dutyName(dutyFilter)));
  const files = st.files.filter((f) => !dutyFilter || f.duty === dutyName(dutyFilter));
  const top = `
    <div class="hs-tiles">
      <div class="hs-tile"><span>근무</span><b>${a.runs}회</b><small>반려 ${a.rejected}회</small></div>
      <div class="hs-tile ${rateCls(a.rate)}"><span>성공률</span><b>${a.rate == null ? '-' : `${a.rate}%`}</b><small>완료 ${a.done} · 일부 ${a.partial} · 문제 ${a.problem}</small></div>
      <div class="hs-tile"><span>평균 근무 시간</span><b>${fmtSec(a.avg_sec)}</b><small>시작 → 끝</small></div>
      <div class="hs-tile"><span>최근 결과</span><div class="hs-trend">${st.trend.map((r) => `<i class="t-${r}" title="${esc(RES[r]?.[0] || r)}"></i>`).join('') || '<small>아직 없음</small>'}</div><small>왼쪽이 오래된 것</small></div>
    </div>
    ${st.duties.length > 1 || st.duties.some((d) => d.runs) ? `<div class="table-wrap"><table class="hs-duties"><thead><tr><th>업무 묶음</th><th class="num">근무</th><th class="num">성공률</th><th class="num">평균 시간</th><th>마지막</th></tr></thead><tbody>
      ${st.duties.map((d) => `<tr class="${dutyFilter === d.id ? 'on' : ''}" data-df="${esc(d.id)}" title="누르면 이 업무 묶음만 보기"><td><b>${esc(d.name)}</b> ${d.verified ? '<small>✔ 검증</small>' : '<small>🎓 첫 근무 전</small>'}</td>
        <td class="num">${d.runs}</td><td class="num">${d.rate == null ? '-' : `<span class="tag ${rateCls(d.rate)}">${d.rate}%</span>`}</td>
        <td class="num">${fmtSec(d.avg_sec)}</td><td>${d.last ? esc(d.last.replace('T', ' ').slice(5, 16)) : '-'}</td></tr>`).join('')}</tbody></table></div>` : ''}
    <div class="hs-bar">
      <div class="seg hire-seg hs-seg"><button type="button" class="${view === 'log' ? 'on' : ''}" data-v="log">🗂 근무 기록 ${hist.length}</button>
        <button type="button" class="${view === 'files' ? 'on' : ''}" data-v="files">📎 결과 파일 ${files.length}</button></div>
      ${dutyFilter ? `<span class="chip">${esc(dutyName(dutyFilter) || '')}만 보는 중 <a href="#" data-df="">✕</a></span>` : ''}
    </div>`;
  const body = view === 'files'
    ? (files.length ? `<ul class="hs-files">${files.map((f) => `<li>${tag(...(RES[f.result] || [f.result, '']))} ${relFile(f.path)}
        <small>${esc(f.at.replace('T', ' ').slice(0, 16))} · ${esc(f.duty)}${f.note && f.note !== f.duty ? ` "${esc(f.note)}"` : ''}</small></li>`).join('')}</ul>`
      : '<p class="hint">아직 결과 파일이 없습니다.</p>')
    : (hist.length ? `<ul class="sh-list">${hist.map((h) => `
    <li><div class="sh-head">${tag(...(RES[h.result] || [h.result, '']))}<b>${esc(h.duty || '')}</b> ${esc(h.note && h.note !== h.duty ? `"${h.note}"` : '')}<small>${h.duration != null ? `${fmtSec(h.duration)} · ` : ''}${esc(h.at.replace('T', ' ').slice(0, 16))}</small></div>
      <p>${esc(h.summary)}</p>
      ${(h.steps || []).length ? `<ul class="sc-steps">${h.steps.map((x) => `<li>${x.status === 'done' ? '✅' : '❌'} ${STEP_ICON[x.type] || ''} ${esc(x.name)} <small>${esc(x.message || '')}</small></li>`).join('')}</ul>` : ''}
      ${Object.keys(h.values || {}).length ? `<p class="sh-vals">${Object.entries(h.values).map(([k, v]) => `${esc(k)}: <b>${esc(v)}</b>`).join(' · ')}</p>` : ''}
      ${(h.ai_texts || []).map((a) => `<details class="sc-ai" open><summary>🤖 ${esc(a.name)} (AI 작성)</summary><div class="md">${mdLite(a.text)}</div></details>`).join('')}
      ${(h.files || []).length ? `<p class="sc-files">📎 ${h.files.map(relFile).join(', ')}</p>` : ''}
      ${h.downloads?.length ? `<p class="sc-files">📎 ${h.downloads.map((x) => runFile(h.run, x)).join(', ')}</p>` : ''}</li>`).join('')}</ul>`
    : '<p class="hint">아직 업무 기록이 없습니다.</p>');
  openStaffModal(`🗂 ${s.avatar} ${s.name} 업무 이력`, top + body);
  $$('#sm-body [data-v]').forEach((b) => (b.onclick = () => openStaffHistory(s, b.dataset.v, dutyFilter)));
  $$('#sm-body [data-df]').forEach((el) => (el.onclick = (e) => {
    e.preventDefault();
    const id = el.dataset.df;
    openStaffHistory(s, view, id === dutyFilter ? '' : id);   // 같은 묶음을 다시 누르면 전체
  }));
}

// ---------------- 🧩 업무 묶음 직접 조립 (고용할 때 / 업무 묶음 추가·고치기)
const CALC_TPL = {
  append: '앞 단계 표들 이어 붙이기', group: '묶어서 통계 (합계·평균·개수)', pivot: '가로 비교표 (줄 × 칸)',
  filter: '조건으로 거르기', sort: '정렬·상위 N개', json: '직접 쓰기 (계산 계획 JSON)',
};
const STAT_OPTS = [['sum', '합계'], ['mean', '평균'], ['min', '최솟값'], ['max', '최댓값'], ['count', '개수'], ['last', '마지막 값']];
const CMP_OPTS = [['>=', '이상'], ['<=', '이하'], ['>', '초과'], ['<', '미만'], ['==', '같음'], ['!=', '다름'], ['between', '사이(최소,최대)'], ['contains', '포함'], ['in', '중 하나(쉼표로)']];
const opt = (list, cur) => list.map(([v, l]) => `<option value="${v}" ${v === cur ? 'selected' : ''}>${l}</option>`).join('');
const csv = (v) => String(v || '').split(',').map((x) => x.trim()).filter(Boolean);
const numOr = (v) => (v !== '' && !Number.isNaN(Number(v)) ? Number(v) : v);

// 계산 단계: 고른 방식과 칸 → 계산 계획
function calcPlan(st, steps) {
  const u = st.ui || {};
  const nameOf = (id) => steps.find((x) => x.id === id)?.name || id;
  switch (u.tpl) {
    case 'append': return [{ op: 'append', tables: (u.tables || []).map(nameOf), source_as: u.source_as || '출처' }];
    case 'group': return [{ op: 'group', by: csv(u.by), stats: [{ column: u.column, stat: u.stat || 'sum', as: u.as || `${u.column}_${u.stat || 'sum'}` }] }];
    case 'pivot': return [{ op: 'pivot', index: u.index, columns: u.columns, values: u.values, stat: u.stat || 'mean' }];
    case 'filter': {
      const v = ['between', 'in'].includes(u.cmp) ? csv(u.value).map(numOr) : numOr(u.value);
      return [{ op: 'filter', column: u.column, cmp: u.cmp || '>=', value: v }];
    }
    case 'sort': return [{ op: 'sort', by: u.by, desc: !!u.desc }, ...(Number(u.n) > 0 ? [{ op: 'top', n: Number(u.n) }] : [])];
    default: return st.plan || [];
  }
}

// AI 초안의 계산 계획 → 조립 화면의 계산 방식 칸 (도구 하나짜리면 그 방식으로, 아니면 '직접 쓰기')
function planToUi(plan, steps) {
  const p = plan || [];
  const idOf = (name) => steps.find((x) => x.name === name)?.id || name;
  const a = p[0] || {};
  if (p.length === 1 && a.op === 'append') return { tpl: 'append', tables: (a.tables || []).map(idOf), source_as: a.source_as || '출처' };
  if (p.length === 1 && a.op === 'group' && (a.stats || []).length === 1) {
    const st = a.stats[0];
    return { tpl: 'group', by: (a.by || []).join(', '), column: st.column, stat: st.stat, as: st.as };
  }
  if (p.length === 1 && a.op === 'pivot') return { tpl: 'pivot', index: a.index, columns: a.columns, values: a.values, stat: a.stat || 'mean' };
  if (p.length === 1 && a.op === 'filter') return { tpl: 'filter', column: a.column, cmp: a.cmp, value: Array.isArray(a.value) ? a.value.join(',') : a.value };
  if (p.length && p.length <= 2 && a.op === 'sort' && (p.length === 1 || p[1].op === 'top')) return { tpl: 'sort', by: a.by, desc: !!a.desc, n: p[1]?.n || 0 };
  return { tpl: p.length ? 'json' : 'append' };
}

function openDutyEditor({ hire = null, staff: s = null, duty = null, restore = null, newMacro = null }) {
  const args = { hire, staff: s, duty };
  const ed = state.ed = restore || {
    name: duty?.name || '',
    steps: JSON.parse(JSON.stringify(duty?.steps || [])).map((x) => (x.type === 'calc' && !x.ui ? { ...x, ui: { tpl: 'json' } } : x)),
  };
  if (newMacro && ed.macros && !ed.macros.some((m) => m.id === newMacro.id)) ed.macros.push({ id: newMacro.id, name: newMacro.name, kind: 'web', file_vars: [] });
  const nextId = () => `s${Math.max(0, ...ed.steps.map((x) => Number(String(x.id).replace(/\D/g, '')) || 0)) + 1}`;
  // 매크로 목록이 오면 다시 그린다 (그 사이에 입력한 값은 먼저 저장해서 지워지지 않게)
  api('/api/macros').then((ms) => { sync(); ed.macros = ms.filter((m) => !m.is_eval); draw(); }).catch(() => { sync(); ed.macros = []; draw(); });

  function sync() {   // 화면의 입력값 → ed
    ed.name = $('#ed-name')?.value ?? ed.name;
    $$('#sm-body .ed-step').forEach((box) => {
      const st = ed.steps[+box.dataset.i];
      if (!st) return;
      const v = (k) => $(`[data-k="${k}"]`, box);
      st.name = v('name')?.value || st.name;
      if (st.type === 'run') {
        // 매크로 목록이 오기 전에는 선택 칸이 비어 있다 → 그때 읽으면 고른 업무가 지워지므로 건너뜀
        if (ed.macros) st.macro = v('macro')?.value || st.macro;
        st.input_from = v('input_from')?.value || undefined;
        const m = (ed.macros || []).find((x) => x.id === st.macro);   // 이름을 안 바꿨으면 고른 업무 이름으로
        if (m && /^개별 업무 실행( \d+)?$/.test(st.name)) st.name = (m.name || m.id).slice(0, 40);
      }
      if (st.type === 'calc') {
        st.input = v('input')?.value || '';
        st.ui = { tpl: v('tpl')?.value || 'json' };
        $$('[data-u]', box).forEach((el) => {
          if (el.type === 'checkbox' && el.dataset.multi) (st.ui[el.dataset.u] ||= []).push(...(el.checked ? [el.value] : []));
          else st.ui[el.dataset.u] = el.type === 'checkbox' ? el.checked : el.value;
        });
        if (st.ui.tpl === 'json') { try { st.plan = JSON.parse(v('plan')?.value || '[]'); } catch (e) { st.planError = true; } }
        else st.plan = calcPlan(st, ed.steps);
      }
      if (st.type === 'ai') { st.instruction = v('instruction')?.value || ''; st.inputs = $$('[data-k="inputs"]:checked', box).map((c) => c.value); }
      if (st.type === 'approve') st.message = v('message')?.value || '';
      if (st.type === 'recv') {
        st.staff = v('staff')?.value || ''; st.duty = v('duty')?.value || ''; st.fresh = v('fresh')?.checked === false ? 'any' : 'today';
        const o = state.staff.list.find((x) => x.id === st.staff);   // 이름을 안 바꿨으면 고른 직원 이름으로
        if (o && /^다른 직원 결과 받기( \d+)?$/.test(st.name)) st.name = `${o.name} 결과`.slice(0, 40);
      }
      if (st.type === 'output') { st.kind = v('kind')?.value || 'excel'; st.include = $$('[data-k="include"]:checked', box).map((c) => c.value); }
    });
  }
  const prior = (i) => ed.steps.slice(0, i);
  const checks = (k, i, cur = []) => prior(i).map((p) => `<label class="ed-chk"><input type="checkbox" data-k="${k}" value="${esc(p.id)}" ${cur.includes(p.id) ? 'checked' : ''}>${STEP_ICON[p.type]} ${esc(p.name)}</label>`).join('') || '<span class="hint">앞 단계가 없습니다</span>';
  const ucheck = (k, i, cur = []) => prior(i).map((p) => `<label class="ed-chk"><input type="checkbox" data-u="${k}" data-multi="1" value="${esc(p.id)}" ${cur.includes(p.id) ? 'checked' : ''}>${STEP_ICON[p.type]} ${esc(p.name)}</label>`).join('') || '<span class="hint">앞 단계가 없습니다</span>';

  function stepBody(st, i) {
    const u = st.ui || {};
    if (st.type === 'run') {
      const m = (ed.macros || []).find((x) => x.id === st.macro);
      const miss = !st.macro && st.missing ? `<div class="ed-missing"><div>⚠ <b>아직 없는 개별 업무</b>: ${esc(st.missing)}</div>
        <div class="actions"><button class="sm" data-talk-make>💬 말로 만들기 (AI가 직접 해 봄)</button><button class="ghost sm" data-go-tab="record">🎬 녹화하러 가기</button></div>
        <small class="hint">녹화로 만들었으면 아래에서 그 업무를 고르세요.</small></div>` : '';
      return `${miss}<label>실행할 개별 업무<select data-k="macro"><option value="">— 고르기 —</option>${(ed.macros || []).map((x) =>
        `<option value="${esc(x.id)}" ${x.id === st.macro ? 'selected' : ''}>${x.kind === 'excel' ? '📊' : '🌐'} ${esc(x.name || x.id)}</option>`).join('')}</select></label>
        ${m?.file_vars?.length && i > 0 ? `<label>입력 파일 (${esc(m.file_vars[0])})<select data-k="input_from"><option value="">근무 지시 때 직접 고름</option>${prior(i).map((p) =>
          `<option value="${esc(p.id)}" ${p.id === st.input_from ? 'selected' : ''}>🔗 앞 단계 '${esc(p.name)}' 결과 파일 사용</option>`).join('')}</select></label>` : ''}`;
    }
    if (st.type === 'calc') {
      const tpl = u.tpl || 'append';
      const f = {
        append: `<div class="vlabel">이어 붙일 표</div><div>${ucheck('tables', i, u.tables)}</div>
          <label>어느 표에서 왔는지 적을 열 이름<input data-u="source_as" value="${esc(u.source_as || '출처')}"></label>`,
        group: `<div class="form-grid"><label>묶을 기준 열 (쉼표로 여러 개)<input data-u="by" value="${esc(u.by || '')}" placeholder="예: 품목"></label>
          <label>계산할 열<input data-u="column" value="${esc(u.column || '')}" placeholder="예: 가격"></label>
          <label>방식<select data-u="stat">${opt(STAT_OPTS, u.stat || 'sum')}</select></label>
          <label>결과 열 이름<input data-u="as" value="${esc(u.as || '')}" placeholder="예: 평균가격"></label></div>`,
        pivot: `<div class="form-grid"><label>줄(세로) 기준 열<input data-u="index" value="${esc(u.index || '')}" placeholder="예: 품목"></label>
          <label>칸(가로) 기준 열<input data-u="columns" value="${esc(u.columns || '')}" placeholder="예: 출처"></label>
          <label>채울 값 열<input data-u="values" value="${esc(u.values || '')}" placeholder="예: 가격"></label>
          <label>방식<select data-u="stat">${opt(STAT_OPTS, u.stat || 'mean')}</select></label></div>`,
        filter: `<div class="form-grid"><label>열<input data-u="column" value="${esc(u.column || '')}"></label>
          <label>조건<select data-u="cmp">${opt(CMP_OPTS, u.cmp || '>=')}</select></label>
          <label class="span2">값<input data-u="value" value="${esc(u.value ?? '')}" placeholder="예: 100 / 사이: -3,3 / 중 하나: A,B"></label></div>`,
        sort: `<div class="form-grid"><label>정렬할 열<input data-u="by" value="${esc(u.by || '')}"></label>
          <label>위에서 몇 개 (0=전부)<input data-u="n" type="number" min="0" value="${esc(u.n || 0)}"></label>
          <label class="check"><input type="checkbox" data-u="desc" ${u.desc ? 'checked' : ''}> 큰 것부터</label></div>`,
        json: `<label>계산 계획 (JSON)<textarea data-k="plan" rows="4" spellcheck="false">${esc(JSON.stringify(st.plan || [], null, 1))}</textarea></label>`,
      }[tpl];
      return `<div class="form-grid"><label>계산할 표 (주 표)<select data-k="input"><option value="">— 앞 단계 고르기 —</option>${prior(i).map((p) =>
          `<option value="${esc(p.id)}" ${p.id === st.input ? 'selected' : ''}>${STEP_ICON[p.type]} ${esc(p.name)}</option>`).join('')}</select></label>
        <label>계산 방식<select data-k="tpl">${Object.entries(CALC_TPL).map(([k, l]) => `<option value="${k}" ${k === tpl ? 'selected' : ''}>${l}</option>`).join('')}</select></label></div>
        ${f}<p class="hint">열 이름은 앞 단계 결과 표의 머리글과 같게 씁니다. 틀리면 근무 때 그 단계에서 멈추고 알려 줍니다.</p>`;
    }
    if (st.type === 'ai') {
      return `<label>AI에게 시킬 일<textarea data-k="instruction" rows="3" placeholder="예: 비교표를 보고 가장 싼 곳과 가격 차이가 큰 품목을 정리하고, 구매 제안을 3줄로 써줘">${esc(st.instruction || '')}</textarea></label>
        <div class="vlabel">AI에게 보여 줄 앞 단계 결과</div><div>${checks('inputs', i, st.inputs || prior(i).map((p) => p.id))}</div>
        <p class="hint">AI는 앞 단계 결과의 숫자만 근거로 쓰고, 추측은 (추정)으로 표시합니다. 결과에는 'AI 작성'이 붙습니다.</p>`;
    }
    if (st.type === 'recv') {   // 📥 다른 직원의 최근 근무 결과(표·파일·AI 글)를 받는다
      const others = state.staff.list.filter((x) => !s || x.id !== s.id);
      const o = others.find((x) => x.id === st.staff);
      return `<div class="form-grid"><label>결과를 받을 직원<select data-k="staff"><option value="">— 고르기 —</option>${others.map((x) =>
          `<option value="${esc(x.id)}" ${x.id === st.staff ? 'selected' : ''}>${x.avatar} ${esc(x.name)}</option>`).join('')}</select></label>
        <label>업무 묶음<select data-k="duty"><option value="">아무 업무든 가장 최근 것</option>${(o?.duties || []).map((d) =>
          `<option value="${esc(d.id)}" ${d.id === st.duty ? 'selected' : ''}>${esc(d.name)}</option>`).join('')}</select></label></div>
        <label class="check"><input type="checkbox" data-k="fresh" ${st.fresh === 'any' ? '' : 'checked'}> 오늘 근무 결과만 받기 (없으면 이 단계에서 멈춤 — 지난 결과로 AI를 돌리지 않게)</label>
        <p class="hint">그 직원이 마지막으로 마친 근무의 표·파일·AI 글을 그대로 가져옵니다. 그 직원의 업무를 다시 돌리지 않습니다.
          그 직원이 아직 근무 중(결재·순서 대기 포함)이면 끝날 때까지 기다렸다가 받습니다 (최대 60분).</p>`;
    }
    if (st.type === 'approve') return `<label>팀장님께 물을 말<input data-k="message" value="${esc(st.message || '여기까지 결과를 확인하고 계속할까요?')}"></label>`;
    if (st.type === 'output') {
      return `<label>결과물 형태<select data-k="kind">${opt([['excel', '엑셀 (표마다 시트 + AI 글 시트)'], ['pdf', 'PDF 보고서'], ['both', '엑셀 + PDF']], st.kind || 'excel')}</select></label>
        <div class="vlabel">넣을 단계 결과</div><div>${checks('include', i, st.include || prior(i).map((p) => p.id))}</div>`;
    }
    return '';
  }

  function draw() {
    const title = duty ? `🧩 업무 묶음 고치기 · ${duty.name}` : hire ? '🧩 업무 묶음 조립 (고용)' : `🧩 ${s.avatar} ${s.name}에게 업무 묶음 추가`;
    openStaffModal(title, `
      <div class="ed-ai"><b>🤖 말로 설명해서 초안 만들기</b>
        <textarea id="ed-desc" rows="3" placeholder="예: 매주 A몰·B몰·C몰에서 사무용품 가격을 모아 품목별로 비교하고, 가장 싼 곳과 가격 차이가 큰 품목을 정리해서 엑셀과 PDF로 보고해줘">${esc(ed.desc || '')}</textarea>
        <div class="actions"><button class="sm" id="ed-plan" ${state.hasKey ? '' : 'disabled'}>🤖 AI가 단계로 나누기</button>
          <span class="hint">만들어 둔 개별 업무 중 맞는 것을 고르고, 없는 업무는 빈칸으로 표시합니다. 아래 단계는 초안으로 바뀝니다.</span></div>
        ${(ed.notes || []).length ? `<ul class="ed-notes">${ed.notes.map((n) => `<li>${esc(n)}</li>`).join('')}</ul>` : ''}</div>
      <label>업무 묶음 이름<input id="ed-name" maxlength="40" value="${esc(ed.name)}" placeholder="예: 시장 상품별 비교 (매주)"></label>
      <div class="ed-steps">${ed.steps.map((st, i) => `
        <div class="ed-step" data-i="${i}">
          <div class="ed-head"><b class="ed-no">${i + 1}</b><span class="ed-type">${STEP_ICON[st.type]} ${STEP_LABEL[st.type]}</span>
            <input data-k="name" value="${esc(st.name)}" maxlength="40" aria-label="단계 이름">
            <button class="ghost xs" data-mv="-1" ${i ? '' : 'disabled'} title="위로">↑</button><button class="ghost xs" data-mv="1" ${i < ed.steps.length - 1 ? '' : 'disabled'} title="아래로">↓</button>
            <button class="ghost xs danger" data-del title="이 단계 빼기">✕</button></div>
          <div class="ed-body">${stepBody(st, i)}</div>
        </div>`).join('') || '<p class="hint">아래 버튼으로 단계를 추가하세요. 보통 ▶ 개별 업무 여러 개 → 🧮 계산·합치기 → 🤖 AI에게 시키기 → 📦 결과물 순서입니다.</p>'}</div>
      <div class="ed-add">${Object.keys(STEP_ICON).map((t) => `<button class="ghost sm" data-add="${t}">＋ ${STEP_ICON[t]} ${STEP_LABEL[t]}</button>`).join('')}</div>
      <p class="ed-err" id="ed-err" hidden></p>
      <div class="actions">${hire ? '<button class="ghost" id="ed-back">← 고용 정보로</button>' : ''}<span class="spacer"></span><button class="primary" id="ed-save">${hire ? '＋ 이 업무 묶음으로 고용' : '저장'}</button></div>`);
    $$('#sm-body [data-add]').forEach((b) => (b.onclick = () => {
      sync();
      const t = b.dataset.add, n = ed.steps.filter((x) => x.type === t).length + 1;
      ed.steps.push({ id: nextId(), type: t, name: `${STEP_LABEL[t]}${n > 1 ? ` ${n}` : ''}`, ...(t === 'calc' ? { ui: { tpl: 'append' } } : {}) });
      draw();
      $('#sm-body .ed-step:last-child')?.scrollIntoView({ block: 'nearest' });
    }));
    $$('#sm-body .ed-step').forEach((box) => {
      const i = +box.dataset.i;
      $$('[data-mv]', box).forEach((b) => (b.onclick = () => { sync(); const j = i + +b.dataset.mv; [ed.steps[i], ed.steps[j]] = [ed.steps[j], ed.steps[i]]; draw(); }));
      $('[data-del]', box).onclick = () => { sync(); ed.steps.splice(i, 1); draw(); };
      $$('[data-k="macro"], [data-k="tpl"], [data-k="staff"]', box).forEach((el) => (el.onchange = () => { sync(); draw(); }));
    });
    if ($('#ed-back')) $('#ed-back').onclick = () => openHire();
    bindGoTabs($('#sm-body'));
    // 🤖 말로 설명 → AI가 단계로 나눈 초안
    $('#ed-plan').onclick = async (e) => {
      sync();
      ed.desc = $('#ed-desc').value.trim();
      if (ed.desc.length < 5) { toast('업무 묶음을 조금 더 자세히 설명해 주세요', 'bad'); return; }
      const btn = e.currentTarget;
      btn.classList.add('loading'); btn.disabled = true;
      try {
        const d = await api('/api/duty/plan', { body: { description: ed.desc } });
        ed.name = d.name;
        ed.steps = d.steps.map((x) => (x.type === 'calc' ? { ...x, ui: planToUi(x.plan, d.steps) } : x));
        ed.notes = [...(d.missing ? [`아직 없는 개별 업무가 ${d.missing}개 있습니다. 빈 단계에서 '말로 만들기'나 녹화로 채우세요.`] : []), ...d.notes];
        toast(`AI가 ${d.steps.length}단계 초안을 만들었습니다. 확인하고 고쳐서 저장하세요`, 'ok');
        draw();
      } catch (err) { toast(err.message, 'bad'); btn.classList.remove('loading'); btn.disabled = false; }
    };
    // 빈 개별 업무 → 말로 만들기 (만든 뒤 이 편집기로 돌아옴)
    $$('#sm-body [data-talk-make]').forEach((b) => (b.onclick = () => {
      sync();
      const i = +b.closest('.ed-step').dataset.i;
      state.talk = { forEditor: { args, ed, i }, goal: ed.steps[i].missing || '' };
      openTalkHire(true);
    }));
    $('#ed-save').onclick = async (e) => {
      sync();
      if (ed.steps.some((x) => x.planError)) { toast('계산 계획(JSON) 모양이 잘못되었습니다', 'bad'); ed.steps.forEach((x) => delete x.planError); return; }
      const body = { duty: { name: ed.name, steps: ed.steps } };
      const btn = e.currentTarget;   // await 뒤에는 e.currentTarget이 비므로 미리 잡아 둔다
      const err$ = $('#ed-err');
      err$.hidden = true; $$('#sm-body .ed-step.bad').forEach((x) => x.classList.remove('bad'));
      btn.classList.add('loading'); btn.disabled = true;
      try {
        if (hire) {
          const r = await api('/api/staff', { body: { ...hire, ...body } });
          toast(`${r.avatar} ${r.name} 직원을 고용했습니다 (업무 묶음: ${ed.name})`, 'ok'); confetti();
        } else if (duty) {
          await api(`/api/staff/${s.id}/duties/${encodeURIComponent(duty.id)}`, { method: 'PUT', body });
          toast('업무 묶음을 고쳤습니다', 'ok');
        } else {
          await api(`/api/staff/${s.id}/duties`, { body });
          toast(`${s.name}에게 업무 묶음 '${ed.name}'을(를) 맡겼습니다`, 'ok');
        }
        closeStaffModal(); showTab('staff'); loadStaff();
      } catch (err) {
        // 저장이 안 된 까닭을 단추 옆에 남기고, 문제 단계(“N번째 단계”)를 빨갛게 표시
        toast(err.message, 'bad');
        err$.textContent = `⚠ 저장하지 못했습니다: ${err.message}`; err$.hidden = false;
        const n = Number((err.message.match(/(\d+)번째 단계/) || [])[1]);
        const bad = n ? $(`#sm-body .ed-step[data-i="${n - 1}"]`) : null;
        if (bad) { bad.classList.add('bad'); bad.scrollIntoView({ block: 'center' }); }
      }
      btn.classList.remove('loading'); btn.disabled = false;
    };
  }
  draw();
}

// 근무 중이거나 결재 대기가 있으면 자주, 아니면 가끔 새로 고침
(function staffLoop() {
  loadStaff().finally(() => {
    const active = state.staff.list.some((s) => ['working', 'approved', 'asking', 'queued'].includes(s.status));
    setTimeout(staffLoop, active ? 2000 : 8000);
  });
})();

// ================================================================ 시작

refreshStatus();
setInterval(refreshStatus, 5000);
loadFavorites().then(checkSites);
setInterval(checkSites, 120000);   // 업무 사이트 접속 상태는 2분마다
// 처음에는 사용 안내부터. '다음부터 바로 시작'을 고른 사람은 마지막에 보던 화면으로
let firstTab = 'guide';
try {
  if (localStorage.getItem('skipGuide') === '1') {
    firstTab = localStorage.getItem('tab') || 'record';
    // 없어진 화면(예: 예전 '평가 결과')을 기억하고 있으면 녹화 화면으로
    if (firstTab === 'guide' || !$(`#tab-${firstTab}`)) firstTab = 'record';
  }
} catch (e) {}
showTab(firstTab);
let firstMode = 'site';
try { firstMode = localStorage.getItem('recMode') || 'site'; } catch (e) {}
setRecMode(firstMode);
