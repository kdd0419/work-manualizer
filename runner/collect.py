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
    return (row.innerText || row.textContent || '').split('\n').map((s) => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
  };
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const out = [];
  // 접근성 표(role=grid/table): 요즘 웹 서비스가 <table> 대신 많이 쓴다
  const ariaCells = (row) => [...row.querySelectorAll('[role=gridcell],[role=cell],[role=rowheader],[role=columnheader]')]
    .filter((c) => c.closest('[role=row]') === row).map((c) => (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim());
  for (const g of document.querySelectorAll('[role=grid],[role=table],[role=treegrid]')) {
    if (!vis(g)) continue;
    const rows = [...g.querySelectorAll('[role=row]')].map(ariaCells).filter((r) => r.length);
    if (rows.length >= 2) out.push({kind: 'grid', selector: css(g), count: rows.length, sample: rows.slice(0, 6)});
  }
  for (const t of document.querySelectorAll('table')) {
    if (!vis(t)) continue;
    const rows = [...t.querySelectorAll('tr')].map(cellsOf).filter((r) => r.length);
    if (rows.length >= 2) out.push({kind: 'table', selector: css(t), count: rows.length, sample: rows.slice(0, 6)});
  }
  const sig = (el) => el.tagName + '.' + [...el.classList].sort().join('.');
  for (const box of document.querySelectorAll('body *')) {
    if (box.children.length < 3 || !vis(box) || box.closest('table,[role=grid],[role=table],[role=treegrid]')) continue;
    const groups = {};
    for (const c of box.children) (groups[sig(c)] ||= []).push(c);
    const best = Object.values(groups).sort((a, b) => b.length - a.length)[0];
    if (!best || best.length < 3) continue;
    const rows = best.filter(vis).map(cellsOf).filter((r) => r.length >= 3);   // 칸이 3개 이상인 줄이 3개 이상
    if (rows.length < 3) continue;
    out.push({kind: 'list', selector: css(box), item: sig(best[0]), count: rows.length, sample: rows.slice(0, 6)});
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
    return (row.innerText || row.textContent || '').split('\n').map((s) => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
  };
  const sig = (el) => el.tagName + '.' + [...el.classList].sort().join('.');
  if (kind === 'grid') {   // 접근성 표: 머리글 줄(columnheader만 있는 줄)은 빼고
    const cellsSel = '[role=gridcell],[role=cell],[role=rowheader],[role=columnheader]';
    return [...box.querySelectorAll('[role=row]')]
      .filter((row) => row.querySelector('[role=gridcell],[role=cell],[role=rowheader]'))
      .map((row) => [...row.querySelectorAll(cellsSel)].filter((c) => c.closest('[role=row]') === row)
        .map((c) => (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim()))
      .filter((r) => r.length);
  }
  let rows = kind === 'table' ? [...box.querySelectorAll('tr')] : [...box.children].filter((c) => !item || sig(c) === item);
  // 표의 머리글 줄(th만 있는 줄, thead 안의 줄)은 데이터가 아니므로 뺀다
  if (kind === 'table') rows = rows.filter((tr) => !tr.closest('thead') && tr.querySelector(':scope > td'));
  return rows.map(cellsOf).filter((r) => r.length);
}
"""


def candidates(page: Page) -> list[dict]:
    try:
        return page.evaluate(CANDIDATES_JS)
    except Exception:
        return []


def read_rows(page: Page, selector: str, kind: str, item: str, columns: list[str], skip_rows: int = 0) -> list[dict] | None:
    """후보에서 행을 읽어 열 이름을 붙인다. 머리글처럼 열 이름과 같은 행은 뺀다. 상자를 못 찾으면 None."""
    raw = page.evaluate(ROWS_JS, [selector, kind, item])
    if raw is None:
        return None
    rows = []
    for cells in raw[skip_rows:]:
        if [c.strip() for c in cells[: len(columns)]] == columns[: len(cells)]:
            continue   # 머리글 줄
        row = {col: (cells[i] if i < len(cells) else "") for i, col in enumerate(columns) if col}
        if any(str(v).strip() for v in row.values()):
            rows.append(row)
    return rows


def save_csv(rows: list[dict], path: Path) -> None:
    cols = list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
