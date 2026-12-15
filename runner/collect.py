"""화면에서 데이터 표 모으기 (1-B): <table>과 '같은 모양이 반복되는 목록'(카드·줄 목록)을 찾아 행으로 읽는다.

AI는 어느 후보를 쓸지와 열 이름만 정한다. 실제 값은 코드가 화면 글자를 그대로 읽는다 (AI가 숫자를 옮겨 적지 않음).
"""
import csv
from pathlib import Path

from playwright.sync_api import Page

# 데이터 후보 찾기: 표, 그리고 같은 태그·클래스의 자식이 5개 이상 반복되는 묶음
CANDIDATES_JS = r"""
() => {
  const css = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const parts = []; let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body) {
      if (cur.id) { parts.unshift('#' + CSS.escape(cur.id)); break; }
      let p = cur.tagName.toLowerCase(); const par = cur.parentElement;
      if (par) { const same = [...par.children].filter((c) => c.tagName === cur.tagName); if (same.length > 1) p += `:nth-of-type(${same.indexOf(cur) + 1})`; }
      parts.unshift(p); cur = par;
    }
    return parts.join(' > ');
  };
  const cellsOf = (row) => {
    const tds = row.querySelectorAll(':scope > td, :scope > th');
    if (tds.length) return [...tds].map((c) => c.innerText.replace(/\s+/g, ' ').trim());
    const lines = (row.innerText || row.textContent || '').split('\n').map((s) => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
    if (lines.length >= 2) return lines;
    // 한 줄로 붙어 보이는 카드(제목·출처가 나란한 글자 조각): 가장 안쪽 요소의 글자를 칸으로
    const leaves = [...row.querySelectorAll('*')].filter((e) => !e.children.length)
      .map((e) => (e.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
    return leaves.length >= 2 ? leaves : lines;
  };
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  // 줄의 첫 링크 주소 (글자 칸과 따로 — 줄마다 칸 수가 달라도 어긋나지 않게)
  const linkOf = (row) => { const a = row.matches('a[href]') ? row : row.querySelector('a[href]');
    return a && /^https?:/.test(a.href) ? a.href : ''; };
  const out = [];
  // 접근성 표(role=grid/table): 요즘 웹 서비스가 <table> 대신 많이 쓴다
  const ariaCells = (row) => [...row.querySelectorAll('[role=gridcell],[role=cell],[role=rowheader],[role=columnheader]')]
    .filter((c) => c.closest('[role=row]') === row).map((c) => (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim());
  for (const g of document.querySelectorAll('[role=grid],[role=table],[role=treegrid]')) {
    if (!vis(g)) continue;
    const els = [...g.querySelectorAll('[role=row]')].filter((r) => ariaCells(r).length);
    const rows = els.map(ariaCells);
    if (rows.length >= 2) out.push({kind: 'grid', selector: css(g), count: rows.length, sample: rows.slice(0, 6), links: els.slice(0, 6).map(linkOf)});
  }
  for (const t of document.querySelectorAll('table')) {
    if (!vis(t)) continue;
    const els = [...t.querySelectorAll('tr')].filter((r) => cellsOf(r).length);
    const rows = els.map(cellsOf);
    if (rows.length >= 2) out.push({kind: 'table', selector: css(t), count: rows.length, sample: rows.slice(0, 6), links: els.slice(0, 6).map(linkOf)});
  }
  const sig = (el) => el.tagName + '.' + [...el.classList].sort().join('.');
  for (const box of document.querySelectorAll('body *')) {
    if (box.children.length < 3 || !vis(box) || box.closest('table,[role=grid],[role=table],[role=treegrid]')) continue;
    const groups = {};
    for (const c of box.children) (groups[sig(c)] ||= []).push(c);
    const best = Object.values(groups).sort((a, b) => b.length - a.length)[0];
    if (!best || best.length < 3) continue;
    // 칸이 3개 이상인 줄이 3개 이상, 또는 칸 2개(예: 뉴스 '제목 + 출처·시간')인 줄이 5개 이상 (제목이 짧은 메뉴는 빼고)
    const items = best.filter(vis).map((el) => [el, cellsOf(el)]);
    let ok = items.filter(([, r]) => r.length >= 3);
    if (ok.length < 3) {
      ok = items.filter(([, r]) => r.length >= 2 && r.join(' ').length >= 15);
      if (ok.length < 5) continue;
    }
    const rows = ok.map(([, r]) => r);
    out.push({kind: 'list', selector: css(box), item: sig(best[0]), count: rows.length, sample: rows.slice(0, 6),
      links: ok.slice(0, 6).map(([el]) => linkOf(el))});
  }
  // 큰 것(행 수 × 칸 수) 먼저, 같은 내용을 감싼 바깥 묶음은 빼고
  out.sort((a, b) => b.count * (b.sample[1] || []).length - a.count * (a.sample[1] || []).length);
  const seen = new Set(); const uniq = [];
  for (const c of out) { const k = JSON.stringify(c.sample[1] || c.sample[0]); if (seen.has(k)) continue; seen.add(k); uniq.push(c); }
  return uniq.slice(0, 6);
}
"""

# 정해 둔 후보(선택자)에서 모든 행 읽기
ROWS_JS = r"""
([selector, kind, item]) => {
  const box = document.querySelector(selector);
  if (!box) return null;
  const cellsOf = (row) => {
    const tds = row.querySelectorAll(':scope > td, :scope > th');
    if (tds.length) return [...tds].map((c) => c.innerText.replace(/\s+/g, ' ').trim());
    const lines = (row.innerText || row.textContent || '').split('\n').map((s) => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
    if (lines.length >= 2) return lines;
    // 한 줄로 붙어 보이는 카드(제목·출처가 나란한 글자 조각): 가장 안쪽 요소의 글자를 칸으로
    const leaves = [...row.querySelectorAll('*')].filter((e) => !e.children.length)
      .map((e) => (e.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
    return leaves.length >= 2 ? leaves : lines;
  };
  // 줄의 첫 링크 주소 (글자 칸과 따로 — 줄마다 칸 수가 달라도 어긋나지 않게)
  const linkOf = (row) => { const a = row.matches('a[href]') ? row : row.querySelector('a[href]');
    return a && /^https?:/.test(a.href) ? a.href : ''; };
  const sig = (el) => el.tagName + '.' + [...el.classList].sort().join('.');
  if (kind === 'grid') {   // 접근성 표: 머리글 줄(columnheader만 있는 줄)은 빼고
    const cellsSel = '[role=gridcell],[role=cell],[role=rowheader],[role=columnheader]';
    return [...box.querySelectorAll('[role=row]')]
      .filter((row) => row.querySelector('[role=gridcell],[role=cell],[role=rowheader]'))
      .map((row) => ({c: [...row.querySelectorAll(cellsSel)].filter((c) => c.closest('[role=row]') === row)
        .map((c) => (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim()), l: linkOf(row)}))
      .filter((r) => r.c.length);
  }
  let rows = kind === 'table' ? [...box.querySelectorAll('tr')] : [...box.children].filter((c) => !item || sig(c) === item);
  // 표의 머리글 줄(th만 있는 줄, thead 안의 줄)은 데이터가 아니므로 뺀다
  if (kind === 'table') rows = rows.filter((tr) => !tr.closest('thead') && tr.querySelector(':scope > td'));
  return rows.map((r) => ({c: cellsOf(r), l: linkOf(r)})).filter((r) => r.c.length);
}
"""


def candidates(page: Page) -> list[dict]:
    try:
        return page.evaluate(CANDIDATES_JS)
    except Exception:
        return []


def read_rows(page: Page, selector: str, kind: str, item: str, columns: list[str], skip_rows: int = 0,
              link_column: str = "") -> list[dict] | None:
    """후보에서 행을 읽어 열 이름을 붙인다. 머리글처럼 열 이름과 같은 행은 뺀다. 상자를 못 찾으면 None.

    link_column: 이름을 주면 줄마다 첫 링크 주소를 그 열에 넣는다 (예: 종목·게시물 상세 화면 주소)."""
    raw = page.evaluate(ROWS_JS, [selector, kind, item])
    if raw is None:
        return None
    rows = []
    for r in raw[skip_rows:]:
        cells = r["c"]
        if [c.strip() for c in cells[: len(columns)]] == columns[: len(cells)]:
            continue   # 머리글 줄
        row = {col: (cells[i] if i < len(cells) else "") for i, col in enumerate(columns) if col}
        if link_column:
            row[link_column] = r.get("l") or ""
        if any(str(v).strip() for v in row.values()):
            rows.append(row)
    return rows


def save_csv(rows: list[dict], path: Path) -> None:
    cols = list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
