// 부서 매뉴얼 포털 화면 — 로그인 · 처음 설정 · 사용자 · 부서 · 기록 (매뉴얼 올리기·승인·조회는 다음 단계)
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const state = { me: null, view: 'manuals', depts: [], users: [] };

async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: { 'X-Portal-Request': '1' } };
  if (opts.body !== undefined) {
    init.method = opts.method || 'POST';
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, init);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== '/api/login' && path !== '/api/me') { showLogin(); throw new Error(data.error || '로그인이 필요합니다.'); }
  if (!res.ok) throw new Error(data.error || `${res.status} 오류`);
  return data;
}

function toast(msg, kind = '') {
  const t = document.createElement('div');
  t.className = `toast ${kind}`;
  t.textContent = msg;
  $('#toasts').append(t);
  setTimeout(() => t.remove(), 4200);
}

function openModal(title, html, locked = false) {
  $('#modal-title').textContent = title;
  $('#modal-body').innerHTML = html;
  $('#modal .modal-box').classList.remove('wide');
  $('#modal').hidden = false;
  $('#modal').dataset.locked = locked ? '1' : '';
  $('#modal-x').hidden = locked;
  setTimeout(() => $('#modal-body input, #modal-body select')?.focus(), 30);
}
const closeModal = () => { if (!$('#modal').dataset.locked) $('#modal').hidden = true; };
const forceClose = () => { $('#modal').dataset.locked = ''; $('#modal').hidden = true; };
$('#modal-x').onclick = closeModal;
$('#modal').onclick = (e) => { if (e.target.id === 'modal') closeModal(); };
addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('#modal').hidden) closeModal(); });

// ---------------------------------------------------------------- 시작: 처음 설정 / 로그인 / 화면
function showOnly(id) { ['#view-setup', '#view-login', '#view-app'].forEach((s) => ($(s).hidden = s !== id)); }
// 로그아웃·다른 사람 로그인 때 앞 사람이 보던 내용(다른 부서 사용자·기록 등)을 화면에서 완전히 지운다
function clearScreens() {
  $$('#view-app tbody').forEach((t) => (t.innerHTML = ''));
  ['#mn-grid', '#md-body', '#md-actions', '#md-title', '#md-meta'].forEach((s) => ($(s).innerHTML = ''));
  $('#ed-md').value = ''; $('#md-pdf').removeAttribute('src');
  $('#mn-detail-box').hidden = true; $('#mn-list-box').hidden = false;
  if (state.mn) Object.assign(state.mn, { q: '', dept: '', cur: null });
  $('#mn-q').value = '';
  ['#uf-q', '#uf-dept', '#uf-role', '#uf-state', '#af-q', '#af-action', '#af-dept', '#af-from', '#af-to'].forEach((s) => ($(s).value = ''));
  $$('.view').forEach((s) => (s.hidden = s.id !== 'view-manuals'));
  $('#me-chip').textContent = ''; $('#top-dept').textContent = '';
  state.users = []; state.depts = [];
  forceClose();
}
function showLogin() { state.me = null; clearScreens(); showOnly('#view-login'); setTimeout(() => $('#li-user').focus(), 30); }

async function boot() {
  const s = await api('/api/setup');
  if (s.needed) { showOnly('#view-setup'); $('#su-user').focus(); return; }
  try { state.me = await api('/api/me'); } catch (e) { showLogin(); return; }
  enterApp();
}

$('#setup-form').onsubmit = async (e) => {
  e.preventDefault();
  $('#su-err').textContent = '';
  if ($('#su-pw').value !== $('#su-pw2').value) { $('#su-err').textContent = '비밀번호 확인이 맞지 않습니다.'; return; }
  try {
    await api('/api/setup', { body: { username: $('#su-user').value, name: $('#su-name').value, password: $('#su-pw').value } });
    toast('관리자 계정을 만들었습니다. 로그인하세요.', 'ok');
    $('#li-user').value = $('#su-user').value;
    showLogin();
  } catch (err) { $('#su-err').textContent = err.message; }
};

$('#login-form').onsubmit = async (e) => {
  e.preventDefault();
  $('#li-err').textContent = '';
  try {
    state.me = await api('/api/login', { body: { username: $('#li-user').value, password: $('#li-pw').value } });
    $('#li-pw').value = '';
    enterApp();
  } catch (err) { $('#li-err').textContent = err.message; }
};

$('#btn-logout').onclick = async () => { await api('/api/logout', { body: {} }).catch(() => {}); showLogin(); };
$('#btn-pw').onclick = () => passwordModal(false);

function enterApp() {
  const u = state.me;
  clearScreens();
  showOnly('#view-app');
  $('#me-chip').textContent = `${u.name} · ${u.dept_name || '전체'} · ${u.role_name}`;
  $('#top-dept').textContent = u.role === 'admin' ? '전체 관리자' : `${u.dept_name} 매뉴얼`;
  $$('#tabs button').forEach((b) => (b.hidden = !!b.dataset.roles && !b.dataset.roles.split(' ').includes(u.role)));
  if (u.must_change_pw) { show('manuals'); passwordModal(true); return; }
  let v = 'manuals';
  try { v = localStorage.getItem('portalView') || 'manuals'; } catch (e) {}
  show($(`#tabs button[data-view="${v}"]`)?.hidden === false ? v : 'manuals');
}

// ---------------------------------------------------------------- 비밀번호 변경 (임시 비밀번호면 꼭 바꿔야 함)
function passwordModal(forced) {
  openModal(forced ? '처음 로그인 — 비밀번호를 바꿔 주세요' : '비밀번호 변경', `
    ${forced ? '<p class="note">관리자가 정해 준 임시 비밀번호입니다. 나만 아는 비밀번호로 바꿔야 포털을 쓸 수 있습니다.</p>' : ''}
    <label>지금 비밀번호<input id="pw-old" type="password" autocomplete="current-password"></label>
    <label>새 비밀번호<input id="pw-new" type="password" autocomplete="new-password" placeholder="8자 이상, 글자+숫자"></label>
    <label>새 비밀번호 확인<input id="pw-new2" type="password" autocomplete="new-password"></label>
    <p class="err" id="pw-err"></p>
    <div class="actions">${forced ? '<button class="ghost" id="pw-out" type="button">로그아웃</button>' : ''}<button class="primary" id="pw-save" type="button">바꾸기</button></div>`, forced);
  $('#pw-save').onclick = async () => {
    if ($('#pw-new').value !== $('#pw-new2').value) { $('#pw-err').textContent = '새 비밀번호 확인이 맞지 않습니다.'; return; }
    try {
      await api('/api/me/password', { body: { old: $('#pw-old').value, new: $('#pw-new').value } });
      forceClose(); toast('비밀번호를 바꿨습니다', 'ok');
      state.me = await api('/api/me'); enterApp();
    } catch (e) { $('#pw-err').textContent = e.message; }
  };
  if (forced) $('#pw-out').onclick = () => { forceClose(); $('#btn-logout').click(); };
}

// ---------------------------------------------------------------- 화면 전환
function show(view) {
  state.view = view;
  $$('#tabs button').forEach((b) => b.classList.toggle('on', b.dataset.view === view));
  $$('.view').forEach((s) => (s.hidden = s.id !== `view-${view}`));
  try { localStorage.setItem('portalView', view); } catch (e) {}
  ({ manuals: loadManuals, users: loadUsers, depts: loadDepts, audit: loadAudit }[view] || (() => {}))();
}
$$('#tabs button').forEach((b) => (b.onclick = () => show(b.dataset.view)));

const roleTag = (u) => `<span class="tag ${u.role}">${esc(u.role_name)}</span>`;
const isAdmin = () => state.me?.role === 'admin';

// ---------------------------------------------------------------- 👥 사용자
async function loadUsers() {
  try {
    [state.users, state.depts] = await Promise.all([api('/api/users'), api('/api/departments')]);
  } catch (e) { toast(e.message, 'bad'); return; }
  $('#users-title').textContent = isAdmin() ? '사용자 (전체)' : `${state.me.dept_name} 사용자`;
  const df = $('#uf-dept');
  df.hidden = !isAdmin();
  if (isAdmin()) {
    const cur = df.value;
    df.innerHTML = '<option value="">모든 부서</option><option value="none">부서 없음 (전체 관리자)</option>'
      + state.depts.map((d) => `<option value="${d.id}">${esc(d.name)}</option>`).join('');
    df.value = cur;
  }
  renderUsers();
}

function renderUsers() {
  const q = $('#uf-q').value.trim().toLowerCase(), dept = $('#uf-dept').value, role = $('#uf-role').value, st = $('#uf-state').value;
  const rows = state.users.filter((u) => (!q || u.name.toLowerCase().includes(q) || u.username.toLowerCase().includes(q))
    && (!dept || (dept === 'none' ? !u.dept_id : String(u.dept_id) === dept)) && (!role || u.role === role)
    && (!st || (st === 'off' ? !u.active : st === 'pw' ? u.active && u.must_change_pw : u.active && !u.must_change_pw)));
  $('#uf-count').textContent = `${rows.length}명${rows.length !== state.users.length ? ` / 전체 ${state.users.length}명` : ''}`;
  $('#users-table tbody').innerHTML = rows.map((u) => `<tr class="${u.active ? '' : 'off'}" data-id="${u.id}">
    <td><b>${esc(u.name)}</b>${u.id === state.me.id ? ' <span class="tag">나</span>' : ''}</td><td>${esc(u.username)}</td>
    <td>${esc(u.dept_name || (u.role === 'admin' ? '전체' : '-'))}</td><td>${roleTag(u)}</td>
    <td>${u.active ? (u.must_change_pw ? '<span class="tag warn">비밀번호 변경 전</span>' : '<span class="tag ok">사용 중</span>') : '<span class="tag bad">사용 중지</span>'}</td>
    <td>${esc(u.last_login || '-')}</td>
    <td class="act">${u.id === state.me.id ? '' : `<button class="sm" data-edit>수정</button><button class="sm" data-reset>비밀번호 초기화</button>`}</td></tr>`).join('');
  $$('#users-table tbody tr').forEach((tr) => {
    const u = state.users.find((x) => x.id === +tr.dataset.id);
    const ed = $('[data-edit]', tr), rs = $('[data-reset]', tr);
    if (ed) ed.onclick = () => userModal(u);
    if (rs) rs.onclick = () => resetPw(u);
  });
}
['#uf-q', '#uf-dept', '#uf-role', '#uf-state'].forEach((s) => $(s).addEventListener('input', renderUsers));

const deptOptions = (cur) => state.depts.map((d) => `<option value="${d.id}" ${d.id === cur ? 'selected' : ''}>${esc(d.name)}</option>`).join('');

function userModal(u) {
  const adding = !u;
  if (isAdmin() && !state.depts.length) { toast('먼저 🏢 부서 화면에서 부서를 만드세요', 'bad'); return; }
  const roleSel = isAdmin() ? `<label>역할<select id="um-role">
      <option value="member" ${!u || u.role === 'member' ? 'selected' : ''}>부서원 — 우리 부서 매뉴얼 보기·올리기</option>
      <option value="manager" ${u?.role === 'manager' ? 'selected' : ''}>부서 관리자 — 우리 부서 사람·매뉴얼 승인 관리</option>
      <option value="admin" ${u?.role === 'admin' ? 'selected' : ''}>전체 관리자 — 모든 부서·사용자 관리</option></select></label>
    <label id="um-dept-box">부서<select id="um-dept">${deptOptions(u?.dept_id ?? state.depts[0]?.id)}</select></label>`
    : `<p class="muted small">부서 관리자는 <b>${esc(state.me.dept_name)}</b>의 부서원만 추가·관리할 수 있습니다.</p>`;
  openModal(adding ? '사용자 추가' : `${u.name} 수정`, `
    ${adding ? '<label>아이디<input id="um-user" maxlength="30" placeholder="영문·숫자 3자 이상 (예: hong.gd)"></label>' : `<p class="muted small">아이디: <b>${esc(u.username)}</b></p>`}
    <label>이름<input id="um-name" maxlength="30" value="${esc(u?.name || '')}"></label>
    ${roleSel}
    ${adding ? '' : `<label class="row-check"><span><input type="checkbox" id="um-active" ${u.active ? 'checked' : ''}> 사용 중 (끄면 로그인할 수 없음)</span></label>`}
    <p class="err" id="um-err"></p>
    <div class="actions"><button class="ghost" type="button" id="um-cancel">취소</button><button class="primary" type="button" id="um-save">${adding ? '추가' : '저장'}</button></div>`);
  const syncDept = () => { if ($('#um-role')) $('#um-dept-box').hidden = $('#um-role').value === 'admin'; };
  if ($('#um-role')) { $('#um-role').onchange = syncDept; syncDept(); }
  $('#um-cancel').onclick = closeModal;
  $('#um-save').onclick = async () => {
    const b = { name: $('#um-name').value };
    if ($('#um-role')) { b.role = $('#um-role').value; b.dept_id = +$('#um-dept').value; }
    if (!adding) b.active = $('#um-active').checked;
    try {
      if (adding) {
        b.username = $('#um-user').value;
        const r = await api('/api/users', { body: b });
        showTempPassword(`${b.name}(${r.username})`, r.temp_password, true);
      } else {
        await api(`/api/users/${u.id}`, { method: 'PUT', body: b });
        closeModal(); toast('저장했습니다', 'ok');
      }
      loadUsers();
    } catch (e) { $('#um-err').textContent = e.message; }
  };
}
$('#btn-user-add').onclick = () => userModal(null);

function showTempPassword(who, pw, isNew) {
  openModal(isNew ? '사용자를 추가했습니다' : '비밀번호를 초기화했습니다', `
    <p><b>${esc(who)}</b>의 임시 비밀번호입니다. 본인에게 직접 전달하세요.</p>
    <div class="pw-box">${esc(pw)}</div>
    <p class="note">이 창을 닫으면 다시 볼 수 없습니다. 처음 로그인할 때 본인이 새 비밀번호로 바꿔야 합니다.</p>
    <div class="actions"><button class="ghost" type="button" id="tp-copy">복사</button><button class="primary" type="button" id="tp-ok">확인</button></div>`);
  $('#tp-copy').onclick = () => navigator.clipboard?.writeText(pw).then(() => toast('복사했습니다', 'ok'), () => toast('복사하지 못했습니다. 직접 적어 두세요', 'bad'));
  $('#tp-ok').onclick = closeModal;
}

function resetPw(u) {
  openModal('비밀번호 초기화', `<p><b>${esc(u.name)}</b>(${esc(u.username)})의 비밀번호를 임시 비밀번호로 바꿀까요?</p>
    <p class="muted small">지금 로그인해 있는 곳은 로그아웃되고, 다음 로그인 때 새 비밀번호를 정해야 합니다.</p>
    <div class="actions"><button class="ghost" type="button" id="rp-no">취소</button><button class="primary" type="button" id="rp-go">초기화</button></div>`);
  $('#rp-no').onclick = closeModal;
  $('#rp-go').onclick = async () => {
    try { const r = await api(`/api/users/${u.id}/reset-password`, { body: {} }); showTempPassword(`${u.name}(${u.username})`, r.temp_password, false); loadUsers(); }
    catch (e) { toast(e.message, 'bad'); }
  };
}

// ---------------------------------------------------------------- 🏢 부서 (전체 관리자)
async function loadDepts() {
  try { state.depts = await api('/api/departments'); } catch (e) { toast(e.message, 'bad'); return; }
  $('#depts-table tbody').innerHTML = state.depts.length ? state.depts.map((d) => `<tr data-id="${d.id}">
    <td><b>${esc(d.name)}</b></td><td>${d.managers ? esc(d.managers) : '<span class="tag warn">지정 안 됨</span>'}</td>
    <td class="num">${d.users}</td><td class="num">${d.manuals}</td><td>${esc(d.created_at.slice(0, 10))}</td>
    <td class="act"><button class="sm" data-ren>이름 바꾸기</button><button class="sm danger" data-del>지우기</button></td></tr>`).join('')
    : '<tr><td colspan="6" class="muted">아직 부서가 없습니다. 위에서 부서를 추가하세요.</td></tr>';
  $$('#depts-table tbody tr[data-id]').forEach((tr) => {
    const d = state.depts.find((x) => x.id === +tr.dataset.id);
    $('[data-ren]', tr).onclick = () => {
      openModal('부서 이름 바꾸기', `<label>새 이름<input id="dn-name" maxlength="30" value="${esc(d.name)}"></label><p class="err" id="dn-err"></p>
        <div class="actions"><button class="primary" type="button" id="dn-save">저장</button></div>`);
      $('#dn-save').onclick = async () => {
        try { await api(`/api/departments/${d.id}`, { method: 'PUT', body: { name: $('#dn-name').value } }); closeModal(); loadDepts(); }
        catch (e) { $('#dn-err').textContent = e.message; }
      };
    };
    $('[data-del]', tr).onclick = () => {
      openModal('부서 지우기', `<p><b>${esc(d.name)}</b> 부서를 지울까요?</p>
        <div class="actions"><button class="ghost" type="button" id="dd-no">취소</button><button class="primary" type="button" id="dd-go">지우기</button></div>`);
      $('#dd-no').onclick = closeModal;
      $('#dd-go').onclick = async () => {
        try { await api(`/api/departments/${d.id}`, { method: 'DELETE', body: {} }); closeModal(); toast('지웠습니다', 'ok'); loadDepts(); }
        catch (e) { closeModal(); toast(e.message, 'bad'); }
      };
    };
  });
}
$('#dept-form').onsubmit = async (e) => {
  e.preventDefault();
  try { await api('/api/departments', { body: { name: $('#dept-name').value } }); $('#dept-name').value = ''; toast('부서를 만들었습니다', 'ok'); loadDepts(); }
  catch (err) { toast(err.message, 'bad'); }
};

// ---------------------------------------------------------------- 🧾 기록
function auditQuery() {
  const p = new URLSearchParams();
  [['q', '#af-q'], ['action', '#af-action'], ['dept', '#af-dept'], ['frm', '#af-from'], ['to', '#af-to']].forEach(([k, s]) => {
    const v = $(s).value.trim();
    if (v) p.set(k, v);
  });
  return p.toString();
}
async function loadAudit() {
  let r;
  const qs = auditQuery();
  try { r = await api(`/api/audit?${qs}`); } catch (e) { toast(e.message, 'bad'); return; }
  const sel = $('#af-action'), cur = sel.value;
  sel.innerHTML = '<option value="">모든 종류</option>' + r.actions.map((a) => `<option ${a === cur ? 'selected' : ''}>${esc(a)}</option>`).join('');
  const ad = $('#af-dept');
  ad.hidden = !isAdmin();
  if (isAdmin()) {
    if (!state.depts.length) state.depts = await api('/api/departments').catch(() => []);
    const c = ad.value;
    ad.innerHTML = '<option value="">모든 부서</option>' + state.depts.map((d) => `<option value="${d.id}">${esc(d.name)}</option>`).join('');
    ad.value = c;
  }
  $('#audit-note').textContent = `${isAdmin() ? '전체' : state.me.dept_name} · ${r.rows.length}건${r.rows.length >= 300 ? ' (최근 300건까지 표시, 전체는 CSV로)' : ''}`;
  $('#audit-csv').href = `/api/audit.csv?${qs}`;
  $('#audit-table tbody').innerHTML = r.rows.map((x) => `<tr><td>${esc(x.at)}</td><td>${esc(x.username || '-')}</td><td>${esc(x.dept_name || '')}</td>
    <td>${esc(x.action)}</td><td>${esc(x.target || '')}</td><td>${esc(x.detail || '')}</td></tr>`).join('')
    || '<tr><td colspan="6" class="muted">조건에 맞는 기록이 없습니다.</td></tr>';
}
let afTimer;
['#af-q', '#af-action', '#af-dept', '#af-from', '#af-to'].forEach((s) => $(s).addEventListener('input', () => {
  clearTimeout(afTimer); afTimer = setTimeout(loadAudit, 300);
}));
$('#af-reset').onclick = () => { ['#af-q', '#af-action', '#af-dept', '#af-from', '#af-to'].forEach((s) => ($(s).value = '')); loadAudit(); };

// ---------------------------------------------------------------- 📘 부서 매뉴얼 (같은 부서면 누구나 올리고 고침)
state.mn = { q: '', dept: '', cur: null };

async function apiForm(path, fd) {   // 파일 올리기 (multipart)
  const res = await fetch(path, { method: 'POST', headers: { 'X-Portal-Request': '1' }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) { showLogin(); throw new Error(data.error || '로그인이 필요합니다.'); }
  if (!res.ok) throw new Error(data.error || `${res.status} 오류`);
  return data;
}
const when = (s) => (s || '').slice(0, 16);

async function loadManuals() {
  $('#mn-detail-box').hidden = true; $('#mn-list-box').hidden = false;
  if (isAdmin()) {
    if (!state.depts.length) state.depts = await api('/api/departments').catch(() => []);
    $('#mn-dept-filter').hidden = false;
    $('#mn-dept-filter').innerHTML = '<option value="">전체 부서</option>' + state.depts.map((d) =>
      `<option value="${d.id}" ${String(d.id) === state.mn.dept ? 'selected' : ''}>${esc(d.name)}</option>`).join('');
  }
  let list;
  try { list = await api(`/api/manuals?q=${encodeURIComponent(state.mn.q)}&dept=${encodeURIComponent(state.mn.dept)}`); }
  catch (e) { toast(e.message, 'bad'); return; }
  const deptName = isAdmin() ? (state.depts.find((d) => String(d.id) === state.mn.dept)?.name || '전체 부서') : state.me.dept_name;
  $('#mn-title').textContent = `${deptName} 매뉴얼${state.mn.q ? ` · '${state.mn.q}' 검색` : ''}`;
  $('#mn-grid').innerHTML = list.map((m) => `<button class="mn-card" type="button" data-id="${m.id}">
    <b>${esc(m.title)}</b>
    <span class="tags">${m.has_md ? '<span class="tag manager">📖 글·사진</span>' : ''}${m.has_pdf ? '<span class="tag">📄 PDF</span>' : ''}
      <span class="tag">v${m.version}</span>${m.steps ? `<span class="tag">${m.steps}단계</span>` : ''}${isAdmin() ? `<span class="tag admin">${esc(m.dept_name)}</span>` : ''}</span>
    <small>${esc(m.updated_name || '-')} · ${esc(when(m.updated_at))} 수정 · 조회 ${m.views}</small></button>`).join('');
  $('#mn-empty').hidden = list.length > 0;
  $('#mn-empty-text').textContent = state.mn.q ? '검색 결과가 없습니다.' : '아직 올린 매뉴얼이 없습니다. ⬆ 매뉴얼 올리기로 첫 매뉴얼을 올려 보세요.';
  $$('#mn-grid .mn-card').forEach((c) => (c.onclick = () => openManual(+c.dataset.id)));
}
let mnTimer;
$('#mn-q').oninput = (e) => { clearTimeout(mnTimer); mnTimer = setTimeout(() => { state.mn.q = e.target.value.trim(); loadManuals(); }, 300); };
$('#mn-dept-filter').onchange = (e) => { state.mn.dept = e.target.value; loadManuals(); };
$('#mn-back').onclick = () => { state.mn.cur = null; loadManuals(); };

// 파일 고르기 칸 (끌어다 놓기 가능)
function dropZone(id, hint) {
  return `<label class="drop" id="${id}-drop"><input type="file" id="${id}" accept=".zip,.pdf" hidden>
    <b>파일을 끌어다 놓거나 눌러서 고르세요</b><br><span id="${id}-name">${hint}</span></label>`;
}
function wireDrop(id) {
  const drop = $(`#${id}-drop`), input = $(`#${id}`);
  const show = () => ($(`#${id}-name`).textContent = input.files[0] ? `✔ ${input.files[0].name} (${Math.ceil(input.files[0].size / 1024)}KB)` : '');
  input.onchange = show;
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add('over'); };
  drop.ondragleave = () => drop.classList.remove('over');
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove('over'); if (e.dataTransfer.files[0]) { input.files = e.dataTransfer.files; show(); } };
}

$('#btn-upload').onclick = async () => {
  if (isAdmin() && !state.depts.length) state.depts = await api('/api/departments').catch(() => []);
  if (isAdmin() && !state.depts.length) { toast('먼저 🏢 부서 화면에서 부서를 만드세요', 'bad'); return; }
  openModal('매뉴얼 올리기', `
    ${dropZone('up-file', '📦 공유용 묶음(.zip) 또는 PDF')}
    <label>제목 <small class="muted">(비우면 파일 안의 제목)</small><input id="up-title" maxlength="100"></label>
    ${isAdmin() ? `<label>부서<select id="up-dept">${state.depts.map((d) => `<option value="${d.id}" ${String(d.id) === state.mn.dept ? 'selected' : ''}>${esc(d.name)}</option>`).join('')}</select></label>`
      : `<p class="muted small"><b>${esc(state.me.dept_name)}</b> 사람 모두가 보고 고칠 수 있게 올라갑니다.</p>`}
    <p class="err" id="up-err"></p>
    <div class="actions"><button class="ghost" type="button" id="up-cancel">취소</button><button class="primary" type="button" id="up-go">올리기</button></div>`);
  wireDrop('up-file');
  $('#up-cancel').onclick = closeModal;
  $('#up-go').onclick = async () => {
    const f = $('#up-file').files[0];
    if (!f) { $('#up-err').textContent = '올릴 파일을 고르세요.'; return; }
    const fd = new FormData();
    fd.append('file', f); fd.append('title', $('#up-title').value);
    if ($('#up-dept')) fd.append('dept_id', $('#up-dept').value);
    $('#up-go').disabled = true;
    try { const r = await apiForm('/api/manuals', fd); closeModal(); toast('매뉴얼을 올렸습니다', 'ok'); openManual(r.id); }
    catch (e) { $('#up-err').textContent = e.message; }
    finally { const b = $('#up-go'); if (b) b.disabled = false; }
  };
};

async function openManual(id) {
  let d;
  try { d = await api(`/api/manuals/${id}`); } catch (e) { toast(e.message, 'bad'); loadManuals(); return; }
  state.mn.cur = d;
  $('#mn-list-box').hidden = true; $('#mn-detail-box').hidden = false; $('#md-edit').hidden = true;
  $('#md-title').textContent = d.title;
  $('#md-meta').textContent = `${d.dept_name} · v${d.version} · ${d.updated_name} ${when(d.updated_at)} 수정 · 처음 올린 사람 ${d.created_name} · 조회 ${d.views}`;
  const base = `/api/manuals/${d.id}`;
  $('#md-actions').innerHTML = `
    ${d.has_md ? '<button class="sm" type="button" id="act-edit">✏️ 고치기</button>' : '<button class="sm" type="button" id="act-title">✏️ 제목</button>'}
    <button class="sm" type="button" id="act-file">⬆ 새 파일로 바꾸기</button>
    <button class="sm" type="button" id="act-vers">🕘 버전 ${d.versions.length}</button>
    ${d.has_md ? `<a class="button" href="/manuals/${d.id}/print" target="_blank" rel="noopener">🖨 인쇄·PDF 저장</a>` : ''}
    ${d.has_pdf ? `<a class="button" href="${base}/v/${d.version}/pdf?download=1">⬇ PDF</a>` : ''}
    <a class="button" href="${base}/download">⬇ 묶음</a>
    ${d.can_delete ? '<button class="sm danger" type="button" id="act-del">🗑 지우기</button>' : ''}`;
  if (d.has_md) { $('#md-body').innerHTML = d.html; $('#md-body').hidden = false; $('#md-pdf').hidden = true; }
  else { $('#md-body').innerHTML = ''; $('#md-body').hidden = true; $('#md-pdf').hidden = false; $('#md-pdf').src = `${base}/v/${d.version}/pdf`; }
  $('#act-edit') && ($('#act-edit').onclick = startEdit);
  $('#act-title') && ($('#act-title').onclick = titleModal);
  $('#act-file').onclick = replaceModal;
  $('#act-vers').onclick = versionsModal;
  $('#act-del') && ($('#act-del').onclick = deleteModal);
}

function startEdit() {
  const d = state.mn.cur;
  $('#ed-title').value = d.title; $('#ed-md').value = d.md || ''; $('#ed-note').value = '';
  $('#ed-conflict').hidden = true; $('#ed-reload').hidden = true;
  $('#md-edit').hidden = false; $('#md-body').hidden = true;
  $('#ed-md').focus();
}
$('#ed-cancel').onclick = () => { $('#md-edit').hidden = true; $('#md-body').hidden = !state.mn.cur?.has_md; };
$('#ed-save').onclick = async () => {
  const d = state.mn.cur;
  $('#ed-save').disabled = true;
  try {
    const r = await api(`/api/manuals/${d.id}`, { method: 'PUT', body: { title: $('#ed-title').value, md: $('#ed-md').value, note: $('#ed-note').value, base_version: d.version } });
    toast(r.unchanged ? '바뀐 내용이 없습니다' : `저장했습니다 (v${r.version})`, 'ok');
    openManual(d.id);
  } catch (e) {
    $('#ed-conflict').textContent = e.message; $('#ed-conflict').hidden = false;
    $('#ed-reload').hidden = !/먼저 고쳤습니다/.test(e.message);
  } finally { $('#ed-save').disabled = false; }
};
$('#ed-reload').onclick = async () => {   // 내 수정 내용은 클립보드에 복사해 두고 최신 내용을 불러옴
  const mine = $('#ed-md').value;
  try { await navigator.clipboard.writeText(mine); toast('내가 고친 내용을 클립보드에 복사해 두었습니다', 'ok'); } catch (e) {}
  const d = await api(`/api/manuals/${state.mn.cur.id}`);
  state.mn.cur = d;
  $('#ed-md').value = d.md || ''; $('#ed-title').value = d.title;
  $('#ed-conflict').textContent = `최신 버전(v${d.version})을 불러왔습니다. 필요한 수정을 다시 넣고 저장하세요.`;
  $('#ed-reload').hidden = true;
};

function titleModal() {
  const d = state.mn.cur;
  openModal('제목 바꾸기', `<label>제목<input id="tt-title" maxlength="100" value="${esc(d.title)}"></label><p class="err" id="tt-err"></p>
    <div class="actions"><button class="primary" type="button" id="tt-save">저장</button></div>`);
  $('#tt-save').onclick = async () => {
    try { await api(`/api/manuals/${d.id}`, { method: 'PUT', body: { title: $('#tt-title').value } }); closeModal(); openManual(d.id); }
    catch (e) { $('#tt-err').textContent = e.message; }
  };
}

function replaceModal() {
  const d = state.mn.cur;
  openModal('새 파일로 바꾸기', `<p class="muted small">새 파일이 <b>v${d.version + 1}</b>이 됩니다. 지금 버전(v${d.version})은 버전 기록에 남아 언제든 되돌릴 수 있습니다.</p>
    ${dropZone('rp-file', '📦 공유용 묶음(.zip) 또는 PDF')}
    <label>무엇이 바뀌었나요? <small class="muted">(선택)</small><input id="rp-note" maxlength="200"></label>
    <p class="err" id="rp-err"></p>
    <div class="actions"><button class="ghost" type="button" id="rp-cancel">취소</button><button class="primary" type="button" id="rp-go">바꾸기</button></div>`);
  wireDrop('rp-file');
  $('#rp-cancel').onclick = closeModal;
  $('#rp-go').onclick = async () => {
    const f = $('#rp-file').files[0];
    if (!f) { $('#rp-err').textContent = '파일을 고르세요.'; return; }
    const fd = new FormData();
    fd.append('file', f); fd.append('note', $('#rp-note').value); fd.append('base_version', d.version);
    try { const r = await apiForm(`/api/manuals/${d.id}/file`, fd); closeModal(); toast(`새 파일로 바꿨습니다 (v${r.version})`, 'ok'); openManual(d.id); }
    catch (e) { $('#rp-err').textContent = e.message; }
  };
}

function versionsModal() {
  const d = state.mn.cur;
  openModal(`버전 기록 — ${d.title}`, `<ul class="ver-list">${d.versions.map((v) => `<li class="${v.version === d.version ? 'cur' : ''}">
      <span class="v">v${v.version}</span>
      <span class="info"><b>${esc(v.how)}</b>${v.note ? ` — ${esc(v.note)}` : ''}<small>${esc(v.by_name || '-')} · ${esc(when(v.created_at))}${v.has_md ? '' : ' · PDF만'}</small></span>
      ${v.version === d.version ? '<span class="tag ok">지금</span>' : `<button class="sm" type="button" data-view="${v.version}">보기</button>
        <button class="sm" type="button" data-restore="${v.version}">되돌리기</button>`}</li>`).join('')}</ul>
    <p class="muted small">되돌리면 그 버전이 새 버전으로 복사됩니다. 중간 기록은 지워지지 않습니다.</p>`);
  $('#modal .modal-box').classList.add('wide');
  $$('#modal-body [data-view]').forEach((b) => (b.onclick = async () => {
    const v = await api(`/api/manuals/${d.id}/versions/${b.dataset.view}`);
    openModal(`v${v.version} 미리보기 — ${v.title}`, v.html ? `<article class="manual">${v.html}</article>`
      : `<iframe class="pdf-frame" src="/api/manuals/${d.id}/v/${v.version}/pdf" title="PDF"></iframe>`);
    $('#modal .modal-box').classList.add('wide');
  }));
  $$('#modal-body [data-restore]').forEach((b) => (b.onclick = async () => {
    try {
      const r = await api(`/api/manuals/${d.id}/restore`, { body: { version: +b.dataset.restore, base_version: d.version } });
      closeModal(); toast(`v${b.dataset.restore} 내용으로 되돌렸습니다 (v${r.version})`, 'ok'); openManual(d.id);
    } catch (e) { toast(e.message, 'bad'); }
  }));
}

function deleteModal() {
  const d = state.mn.cur;
  openModal('매뉴얼 지우기', `<p><b>${esc(d.title)}</b>을(를) 지울까요?</p>
    <p class="muted small">부서 목록에서 사라집니다. 기록은 남습니다.</p>
    <div class="actions"><button class="ghost" type="button" id="dl-no">취소</button><button class="primary" type="button" id="dl-go">지우기</button></div>`);
  $('#dl-no').onclick = closeModal;
  $('#dl-go').onclick = async () => {
    try { await api(`/api/manuals/${d.id}`, { method: 'DELETE', body: {} }); closeModal(); toast('지웠습니다', 'ok'); state.mn.cur = null; loadManuals(); }
    catch (e) { toast(e.message, 'bad'); }
  };
}

boot().catch((e) => toast(e.message, 'bad'));
