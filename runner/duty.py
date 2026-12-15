"""업무 묶음 근무 (구조 변경 B): 직원이 맡은 업무 묶음의 단계를 차례로 처리하고, 결과를 다음 단계로 넘긴다.

단계 종류 (steps[].type)
  recv     📥 다른 직원 결과 받기: staff=직원 id, duty=업무 묶음 id(없으면 아무거나), fresh=today(오늘 결과만)|any
  run      ▶ 개별 업무 실행: 매크로(녹화·말로 만든 것, 웹·엑셀). input_from=앞 단계 id면 그 결과 파일을 매크로의 파일 변수에 넣음
  calc     🧮 계산·합치기: 계산 도구 상자. input=주 표를 줄 단계 id. 앞 단계들의 표는 '단계 이름'으로 쓸 수 있음 (append·join)
  ai       🤖 AI에게 시키기: instruction(자유 지시) + inputs(앞 단계들의 표·글) → 글(마크다운). 결과에 'AI 작성' 표시
  approve  📝 팀장 확인: 멈추고 결재를 기다림 (승인하면 계속, 반려하면 멈춤)
  output   📦 결과물 만들기: kind=excel(표마다 시트 + AI 글 시트) | pdf(보고서), include=넣을 단계 id들

결재 대기: 근무 폴더에 approval.json을 쓰고 answer.json(관리 화면이 씀)을 기다린다.
개별 업무가 실패하면 기본으로 '나머지로 계속할까요?'를 묻는다 (사용자 결정).

명령줄: python -m runner.duty --duty-file 묶음.json [--values-file 값.json] [--ask-each-time]
출력:   DUTY_DIR=<근무 폴더>  (시작하자마자) ... DUTY_JSON=<근무 폴더>/duty_result.json
"""
import argparse
import csv
import html
import json
import re
import time
from datetime import datetime
from pathlib import Path

from analyzer.josa import fix_josa

from . import calc
from .common import ROOT

RUNS = ROOT / "runs"
APPROVAL_TIMEOUT = 12 * 3600   # 결재를 최대 12시간 기다림
STEP_KIND = {"recv": "📥 다른 직원 결과", "run": "▶ 개별 업무", "calc": "🧮 계산·합치기", "ai": "🤖 AI에게 시키기", "approve": "📝 팀장 확인", "output": "📦 결과물"}


class DutyStop(Exception):
    pass


def _safe(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣_]+", "_", str(name)).strip("_") or "결과"


def rel(path: Path) -> str:
    """runs/ 기준 상대 경로 (관리 화면 링크용)."""
    try:
        return Path(path).resolve().relative_to(RUNS.resolve()).as_posix()
    except ValueError:
        return str(path)


def load_table(path: Path) -> list[dict]:
    """CSV·엑셀(첫 시트) → 표."""
    p = Path(path)
    if p.suffix.lower() == ".csv":
        for enc in ("utf-8-sig", "cp949"):
            try:
                with open(p, encoding=enc, newline="") as f:
                    return list(csv.DictReader(f))
            except UnicodeDecodeError:
                continue
        return []
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        ws = load_workbook(p, read_only=True, data_only=True).worksheets[0]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []
        head = [str(h) if h is not None else f"열{i + 1}" for i, h in enumerate(rows[0])]
        return [dict(zip(head, r)) for r in rows[1:] if any(v is not None for v in r)]
    return []


# ------------------------------------------------------------------ 결재 (관리 화면과 파일로 주고받기)

def ask_leader(run_dir: Path, step: dict, question: str, options: list[str], preview: str, log) -> str:
    """approval.json을 쓰고 answer.json을 기다린다. 고른 선택지를 돌려준다."""
    ans = run_dir / "answer.json"
    ans.unlink(missing_ok=True)
    (run_dir / "approval.json").write_text(json.dumps(
        {"step": step.get("id"), "name": step.get("name"), "question": question, "options": options,
         "preview": preview[:3000], "asked_at": datetime.now().isoformat(timespec="seconds")},
        ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"   📝 팀장 결재 대기: {question}")
    t = time.time()
    while time.time() - t < APPROVAL_TIMEOUT:
        if ans.exists():
            try:
                a = json.loads(ans.read_text(encoding="utf-8"))
            except Exception:
                time.sleep(1)
                continue
            (run_dir / "approval.json").unlink(missing_ok=True)
            ans.unlink(missing_ok=True)
            choice = a.get("choice") if a.get("choice") in options else options[-1]
            log(f"   ✔ 팀장 결정: {choice}" + (f" ({a['note']})" if a.get("note") else ""))
            return choice
        time.sleep(1.5)
    (run_dir / "approval.json").unlink(missing_ok=True)
    raise DutyStop("결재를 12시간 동안 받지 못해 멈췄습니다.")


# ------------------------------------------------------------------ 단계 실행

def _tables_by_name(results: dict, steps: list[dict]) -> dict[str, list[dict]]:
    """앞 단계들의 표를 '단계 이름'(표가 여러 개면 '단계 이름/표 이름')으로."""
    out = {}
    for st in steps:
        r = results.get(st["id"])
        if not r:
            continue
        tabs = r.get("tables") or {}
        for i, (tn, rows) in enumerate(tabs.items()):
            out[st["name"] if i == 0 else f"{st['name']}/{tn}"] = rows
            out.setdefault(tn, rows)
    return out


def _first_table(r: dict) -> list[dict]:
    return next(iter((r or {}).get("tables", {}).values()), [])


def step_run(st: dict, results: dict, values: dict, run_dir: Path, ask_each: bool, log) -> dict:
    from .macro import load_macro, resolve_variables, run_macro
    path = ROOT / "macros" / f"{st['macro']}.json"
    if not path.exists():
        raise ValueError(f"개별 업무 '{st['name']}'의 매크로가 없습니다 ({st['macro']}).")
    macro = load_macro(path)
    over = {k: str(v) for k, v in (st.get("values") or {}).items() if v not in (None, "")}
    over.update({k: str(v) for k, v in (values or {}).items() if v not in (None, "")})
    src = st.get("input_from")
    if src:   # 🔗 앞 단계 결과 파일 → 이 매크로의 파일 변수
        files = [f for f in (results.get(src) or {}).get("files", []) if re.search(r"\.(xlsx|xlsm|csv)$", f, re.I)]
        fvar = next((v["name"] for v in macro["variables"] if v.get("type") == "file"), None)
        if not files or not fvar:
            raise ValueError(f"'{st['name']}'에 넘길 앞 단계 결과 파일이 없거나, 이 업무에 입력 파일 칸이 없습니다.")
        over[fvar] = str(RUNS / files[0])
    over = {k: v for k, v in over.items() if k in {v["name"] for v in macro["variables"]}}
    vals = resolve_variables(macro, over)
    confirm = None
    if ask_each:   # 'AI 판단이 필요할 때마다 보고받기': 데이터를 바꾸는 단계마다 결재
        confirm = lambda s: ask_leader(run_dir, st, f"'{st['name']}' {s['step']}단계 '{s.get('description', '')}'는 데이터를 바꿉니다. 실행할까요?",  # noqa: E731
                                       ["실행", "건너뛰지 말고 멈춤"], "", log) == "실행"
    r = run_macro(path, vals, headless=True, allow_changes=True, confirm=confirm, log=lambda s: log("      " + s))
    files = [rel(Path(r["run_dir"]) / f) for f in r.get("downloads", [])]
    tables = {}
    for f in files:
        rows = load_table(RUNS / f)
        if rows:
            tables[Path(f).stem] = rows
    out = {"status": "done" if r["success"] else "failed", "files": files, "tables": tables,
           "message": f"{r['succeeded']}/{r['total']}단계" + ("" if r["success"] else f" — {r.get('stop_message') or ''}")}
    return out


def step_calc(st: dict, results: dict, steps: list[dict], run_dir: Path, log) -> dict:
    tables = _tables_by_name(results, steps)
    main = _first_table(results.get(st.get("input"))) if st.get("input") else []
    if not main and st.get("input"):
        raise ValueError(f"'{st['name']}'에서 계산할 표가 없습니다 (앞 단계 결과가 비어 있음).")
    plan = calc.normalize(st["plan"])
    for p in plan:   # 이어 붙이기에서 지금 표의 출처 이름
        if p.get("op") == "append" and not p.get("self_name") and st.get("input"):
            p["self_name"] = next((s["name"] for s in steps if s["id"] == st["input"]), "기준")
    rows = calc.run(plan, main, tables)
    name = st.get("as") or st["name"]
    f = run_dir / f"{_safe(name)}.xlsx"
    calc.save_xlsx(rows, f, name)
    log(f"   🧮 {len(rows)}행: " + " / ".join(calc.describe(plan))[:200])
    return {"status": "done", "files": [rel(f)], "tables": {name: rows}, "message": f"결과 {len(rows)}행",
            "describe": calc.describe(plan)}


def _as_text(rows: list[dict], limit: int = 150) -> str:
    if not rows:
        return "(빈 표)"
    cols = list(dict.fromkeys(k for r in rows[:limit] for k in r))
    lines = [",".join(cols)] + [",".join(str(r.get(c, "")).replace(",", " ") for c in cols) for r in rows[:limit]]
    return "\n".join(lines) + (f"\n… (총 {len(rows)}행 중 {limit}행만)" if len(rows) > limit else "")


def step_ai(st: dict, results: dict, steps: list[dict], run_dir: Path, log) -> dict:
    from analyzer.common import fill_prompt, load_prompt
    from analyzer.llm_client import generate, last_model
    parts = []
    for sid in st.get("inputs") or [s["id"] for s in steps if s["id"] in results]:
        r = results.get(sid) or {}
        nm = next((s["name"] for s in steps if s["id"] == sid), sid)
        for tn, rows in (r.get("tables") or {}).items():
            parts.append(f"### 표: {nm} / {tn} ({len(rows)}행)\n{_as_text(rows)}")
        if r.get("text"):
            parts.append(f"### 글: {nm}\n{r['text'][:4000]}")
    text = generate(fill_prompt(load_prompt("duty_ai"), INSTRUCTION=st["instruction"],
                                INPUTS="\n\n".join(parts) or "(앞 단계 결과 없음)"), timeout=90).strip()
    f = run_dir / f"{_safe(st['name'])}.md"
    f.write_text(text, encoding="utf-8")
    log(f"   🤖 {last_model()}: {text[:120].replace(chr(10), ' ')}…")
    return {"status": "done", "files": [rel(f)], "text": text, "tables": {}, "message": f"AI 작성 ({last_model()})"}


RECV_BUSY = {"working": "근무 중", "asking": "근무 중(결재 대기)", "approved": "근무 시작 직전",
             "pending": "지시 결재 대기 중", "queued": "순서 대기 중"}
RECV_WAIT = 60 * 60   # 다른 직원 근무를 기다리는 최대 시간(초)
RECV_POLL = 5


def _latest_result(s: dict, did: str) -> dict | None:
    """그 직원의 가장 최근 완료(일부 빠짐 포함) 근무 기록. did가 있으면 그 업무 묶음만.
    첫 근무(교육) 기록은 duty_id가 비어 있다 → 고용할 때 받은 첫 업무 묶음의 결과로 본다."""
    first = (s.get("duties") or [{}])[0].get("id", "")
    return next((h for h in s.get("history", []) if h.get("result") in ("done", "partial") and h.get("run")
                 and (not did or (h.get("duty_id") or first) == did)), None)


def _staff_file(sid: str) -> dict | None:
    sp = ROOT / "staff" / f"{sid}.json"
    if not re.fullmatch(r"s\d{8,}", sid or "") or not sp.exists():
        return None
    return json.loads(sp.read_text(encoding="utf-8"))


def _ask_server_assign(sid: str, did: str) -> str:
    """관리 서버에 그 직원의 업무 묶음을 지금 지시해 달라고 요청 (결재 방식은 그 직원 설정대로). 결과 문장."""
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:8000/api/staff/{sid}/auto-assign",
                                 data=json.dumps({"duty": did, "why": "📥 결과를 받을 직원이 요청"}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8")).get("message", "")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8")).get("error", str(e))
        except Exception:
            return str(e)
    except Exception as e:
        return f"관리 서버에 요청하지 못했습니다 ({e.__class__.__name__})"


def prepare_recv(steps: list[dict], run_dir: Path, log) -> None:
    """근무 시작 전: '오늘 결과만' 받는 단계 중 그 직원이 오늘 근무하지 않았고 지금 쉬는 중이면 한 번에 물어본다.
    ① 그 직원들에게 지금 근무시키고 기다리기 ② 지난 결과로 받기 ③ 멈춤. (근무 중인 직원은 step_recv가 알아서 기다림)"""
    today = datetime.now().date().isoformat()
    miss = []
    for st in steps:
        if st["type"] != "recv" or st.get("fresh", "today") != "today":
            continue
        s = _staff_file(str(st.get("staff") or ""))
        if not s or s.get("status") in RECV_BUSY:
            continue
        h = _latest_result(s, st.get("duty") or "")
        if not h or not str(h.get("at", "")).startswith(today):
            miss.append((st, s, h))
    if not miss:
        return
    names = ", ".join(f"'{s['name']}'" for _, s, _ in miss)
    lasts = ", ".join(f"{s['name']} {str(h.get('at', ''))[5:16].replace('T', ' ')}" if h else f"{s['name']} 없음" for _, s, h in miss)
    n = len(miss)
    opt_run = f"{n}명에게 지금 근무시키고 기다리기" if n > 1 else "그 직원에게 지금 근무시키고 기다리기"
    opt_old = "지난 결과로 받기"
    opts = [opt_run] + ([opt_old] if all(h for _, _, h in miss) else []) + ["멈춤"]
    ch = ask_leader(run_dir, {"id": miss[0][0]["id"], "name": "결과 받기 준비"},
                    f"{names} 직원의 오늘 근무 결과가 없습니다 (마지막 결과: {lasts}). 어떻게 할까요?", opts,
                    "· 지금 근무시키기: 그 직원들이 지금 근무하고(결재 방식은 각 직원 설정대로), 끝나면 결과를 받아 이어서 합니다.\n"
                    "· 지난 결과로 받기: 이번만 마지막 결과를 그대로 씁니다.", log)
    if ch == "멈춤":
        raise DutyStop(f"{names} 직원의 오늘 근무 결과가 없어 팀장님이 멈추라고 했습니다.")
    if ch == opt_old:
        for st, _, _ in miss:
            st["fresh"] = "any"   # 이번 근무에서만 (저장된 업무 묶음은 그대로)
        log("   ↪ 이번에는 지난 결과로 받습니다")
        return
    asked = set()
    for st, s, _ in miss:
        key = (s["id"], st.get("duty") or "")
        if key in asked:
            continue
        asked.add(key)
        msg = _ask_server_assign(s["id"], st.get("duty") or "")
        log(f"   ▶ '{s['name']}' 직원에게 근무 지시: {msg}")


def step_recv(st: dict, log) -> dict:
    """📥 다른 직원 결과 받기: 그 직원의 최근 완료 근무 결과(표·파일·AI 글)를 가져온다. 매크로를 다시 돌리지 않음."""
    sid = str(st.get("staff") or "")
    sp = ROOT / "staff" / f"{sid}.json"
    if not re.fullmatch(r"s\d{8,}", sid) or not sp.exists():
        raise ValueError("결과를 받을 직원이 없습니다 (해고했거나 고르지 않음).")
    s = json.loads(sp.read_text(encoding="utf-8"))
    # 그 직원이 아직 근무 중(결재 대기·순서 대기 포함)이면 끝날 때까지 기다린다 — 끝나기 전 결과를 받지 않게
    waited, t0 = False, time.time()
    while s.get("status") in RECV_BUSY:
        if time.time() - t0 > RECV_WAIT:
            raise ValueError(f"'{s['name']}' 직원이 {RECV_WAIT // 60}분이 지나도 근무를 마치지 않아 기다리기를 멈췄습니다 "
                             f"(상태: {RECV_BUSY[s['status']]}). 그 직원 근무가 끝난 뒤 다시 지시해 주세요.")
        if not waited:
            log(f"   ⏳ '{s['name']}' 직원이 {RECV_BUSY[s['status']]}이라 근무가 끝나기를 기다립니다 (최대 {RECV_WAIT // 60}분)")
            waited = True
        time.sleep(RECV_POLL)
        s = json.loads(sp.read_text(encoding="utf-8"))
    if waited:
        log(f"   ✔ '{s['name']}' 직원 근무가 끝났습니다 ({round(time.time() - t0)}초 기다림)")
    h = _latest_result(s, st.get("duty") or "")
    if not h:
        raise ValueError(f"'{s['name']}' 직원의 끝난 근무 결과가 아직 없습니다.")
    if st.get("fresh", "today") == "today" and not str(h.get("at", "")).startswith(datetime.now().date().isoformat()):
        raise ValueError(f"'{s['name']}' 직원의 오늘 근무 결과가 없습니다 (마지막 결과 {str(h.get('at', ''))[:16].replace('T', ' ')}).")
    rp = RUNS / h["run"] / "duty_result.json"
    if rp.exists():
        r = json.loads(rp.read_text(encoding="utf-8"))
    elif (RUNS / h["run"]).is_dir() and h.get("files"):
        # 첫 근무(교육, AI 직접 조작)는 duty_result.json이 없다 → 기록에 남은 결과 파일을 그대로 받는다
        r = {"steps": [{"status": "done", "type": "run", "name": "첫 근무", "files": h["files"]}]}
    else:
        raise ValueError(f"'{s['name']}' 직원의 근무 기록 폴더({h['run']})가 없습니다.")
    tables, files, texts = {}, [], []
    for x in r.get("steps", []):
        if x.get("status") != "done" or x.get("type") == "output":   # 결과물(합친 엑셀)은 같은 표가 겹쳐 빼고, 원래 표를 받는다
            continue
        for f in x.get("files", []):
            if re.search(r"\.(csv|xlsx|xlsm)$", f, re.I) and (RUNS / f).exists():
                rows = load_table(RUNS / f)
                if rows:
                    tables[f"{s['name']}/{Path(f).stem}"] = rows
                    files.append(f)
        if x.get("text"):
            texts.append(f"[{s['name']} · {x['name']}]\n{x['text']}")
    if not tables and not texts:
        raise ValueError(f"'{s['name']}' 직원의 마지막 근무 결과에 표나 글이 없습니다.")
    when = str(h.get("at", ""))[:16].replace("T", " ")
    log(f"   📥 {s['name']} ({when}): 표 {len(tables)}개" + (f", 글 {len(texts)}개" if texts else ""))
    return {"status": "done", "files": files, "tables": tables, "text": "\n\n".join(texts),
            "message": f"{s['name']} 직원 {when} 결과 · 표 {len(tables)}개" + (f" · 글 {len(texts)}개" if texts else "")}


def step_output(st: dict, results: dict, steps: list[dict], run_dir: Path, title: str, log) -> dict:
    inc = st.get("include") or [s["id"] for s in steps if s["id"] in results and s["type"] != "output"]
    picked = [(next(s for s in steps if s["id"] == sid), results[sid]) for sid in inc if sid in results]
    files = []
    if st.get("kind", "excel") in ("excel", "both"):
        from openpyxl import Workbook
        wb = Workbook()
        wb.remove(wb.active)
        used = set()
        for s, r in picked:
            for tn, rows in (r.get("tables") or {}).items():
                nm = re.sub(r"[\\/*?:\[\]]", "_", s["name"])[:28] or "표"
                while nm in used:
                    nm = nm[:26] + str(len(used))
                used.add(nm)
                ws = wb.create_sheet(nm)
                cols = list(dict.fromkeys(k for row in rows for k in row))
                ws.append(cols)
                for row in rows:
                    ws.append([row.get(c) for c in cols])
            if r.get("text"):
                ws = wb.create_sheet(re.sub(r"[\\/*?:\[\]]", "_", s["name"])[:28] + "(AI)")
                ws.append([f"AI 작성 — {s['name']}"])
                for line in r["text"].splitlines():
                    ws.append([line])
                ws.column_dimensions["A"].width = 120
        if not wb.sheetnames:
            wb.create_sheet("결과").append(["넣을 표가 없습니다"])
        f = run_dir / f"{_safe(title)}_{datetime.now():%Y%m%d}.xlsx"
        wb.save(f)
        files.append(rel(f))
    if st.get("kind") in ("pdf", "both"):
        files.append(rel(_pdf(picked, run_dir, title)))
    log(f"   📦 결과물: {', '.join(Path(f).name for f in files)}")
    return {"status": "done", "files": files, "tables": {}, "message": "결과물을 만들었습니다"}


def _pdf(picked: list, run_dir: Path, title: str) -> Path:
    """표와 AI 글을 담은 보고서 PDF (Chromium 인쇄)."""
    import markdown
    from playwright.sync_api import sync_playwright
    body = [f"<h1>{html.escape(title)}</h1><p class='m'>{datetime.now():%Y-%m-%d %H:%M} · AI 직원 업무 보고</p>"]
    for s, r in picked:
        body.append(f"<h2>{html.escape(s['name'])}</h2>")
        for tn, rows in (r.get("tables") or {}).items():
            cols = list(dict.fromkeys(k for row in rows[:300] for k in row))
            body.append("<table><tr>" + "".join(f"<th>{html.escape(str(c))}</th>" for c in cols) + "</tr>"
                        + "".join("<tr>" + "".join(f"<td>{html.escape(str(row.get(c, '') if row.get(c) is not None else ''))}</td>" for c in cols)
                                  + "</tr>" for row in rows[:300]) + "</table>")
        if r.get("text"):
            body.append("<div class='ai'><b>🤖 AI 작성</b>" + markdown.markdown(r["text"], extensions=["tables"]) + "</div>")
    doc = ("<html><head><meta charset='utf-8'><style>body{font-family:'Malgun Gothic',sans-serif;font-size:12px;margin:24px}"
           "h1{font-size:20px}h2{font-size:15px;margin-top:22px;border-bottom:1px solid #ccc}table{border-collapse:collapse;width:100%;margin:6px 0}"
           "th,td{border:1px solid #ccc;padding:3px 6px;text-align:left}th{background:#f1f2f8}.m{color:#777}.ai{background:#f6f7fb;padding:8px 12px;border-radius:6px}"
           "</style></head><body>" + "".join(body) + "</body></html>")
    f = run_dir / f"{_safe(title)}_{datetime.now():%Y%m%d}.pdf"
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(doc)
        pg.pdf(path=str(f), format="A4", print_background=True)
        b.close()
    return f


# ------------------------------------------------------------------ 묶음 전체

def run_duty(duty: dict, values: dict | None = None, ask_each: bool = False, log=print, run_dir: Path | None = None) -> dict:
    """values: {단계 id: {변수: 값}}. 돌려주는 값은 duty_result.json 내용."""
    steps = duty["steps"]
    run_dir = run_dir or (RUNS / f"duty_{_safe(duty.get('name', 'duty'))}_{datetime.now():%Y%m%d_%H%M%S}")
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"DUTY_DIR={run_dir}", flush=True)
    results: dict[str, dict] = {}
    out = {"name": duty.get("name"), "status": "done", "message": "", "run_dir": str(run_dir), "steps": [],
           "outputs": [], "started_at": datetime.now().isoformat(timespec="seconds")}
    total = len(steps)
    try:
        steps = [dict(x) for x in steps]   # prepare_recv가 이번 근무에서만 바꿀 수 있게 복사
        prepare_recv(steps, run_dir, log)
        for i, st in enumerate(steps, 1):
            log(f"[단계 {i}/{total}] {STEP_KIND.get(st['type'], st['type'])} · {st['name']}")
            try:
                if st["type"] == "run":
                    r = step_run(st, results, (values or {}).get(st["id"]), run_dir, ask_each, log)
                elif st["type"] == "recv":
                    r = step_recv(st, log)
                elif st["type"] == "calc":
                    r = step_calc(st, results, steps, run_dir, log)
                elif st["type"] == "ai":
                    r = step_ai(st, results, steps, run_dir, log)
                elif st["type"] == "approve":
                    prev = "\n".join(f"- {s['name']}: {results[s['id']].get('message', '')}" for s in steps[:i - 1] if s["id"] in results)
                    ch = ask_leader(run_dir, st, st.get("message") or "여기까지 결과를 확인하고 계속할까요?", ["계속", "멈춤"], prev, log)
                    if ch != "계속":
                        raise DutyStop("팀장님이 멈추라고 했습니다.")
                    r = {"status": "done", "files": [], "tables": {}, "message": "팀장 승인"}
                elif st["type"] == "output":
                    r = step_output(st, results, steps, run_dir, duty.get("name", "업무 결과"), log)
                    out["outputs"] += r["files"]
                else:
                    raise DutyStop(f"모르는 단계 종류: {st['type']}")
            except DutyStop:
                raise
            except Exception as e:
                from .common import friendly_error   # 영어 오류는 한국어 설명으로 (브라우저·Excel을 못 켬 등)
                r = {"status": "failed", "files": [], "tables": {}, "message": friendly_error(e)[:300]}
            results[st["id"]] = r
            out["steps"].append({"id": st["id"], "name": st["name"], "type": st["type"], "status": r["status"],
                                 "message": r.get("message", ""), "files": r.get("files", []),
                                 "text": (r.get("text") or "")[:6000], "describe": r.get("describe", [])})
            log(f"   → {'완료' if r['status'] == 'done' else '실패'}: {r.get('message', '')}")
            if r["status"] != "done":
                # 사용자 결정: 개별 업무가 실패하면 멈추고 물어보기
                why = r.get("message", "")[:120].rstrip(". ")
                ch = ask_leader(run_dir, st, f"'{st['name']}' 단계가 실패했습니다 — {why}. 나머지 단계로 계속할까요?",
                                ["나머지로 계속", "멈춤"], "", log)
                if ch != "나머지로 계속":
                    raise DutyStop(f"'{st['name']}' 단계 실패 후 팀장님이 멈추라고 했습니다.")
                del results[st["id"]]   # 실패한 단계 결과는 다음 단계에 넘기지 않음
        failed = [s["name"] for s in out["steps"] if s["status"] != "done"]
        out["message"] = (f"{total}단계를 모두 마쳤습니다." if not failed
                          else fix_josa(f"{total}단계 중 '{', '.join(failed)}'은(는) 빠진 채로 마쳤습니다."))
        if failed:
            out["status"] = "partial"
    except DutyStop as e:
        out.update(status="stopped", message=str(e))
    out["finished_at"] = datetime.now().isoformat(timespec="seconds")
    (run_dir / "duty_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    log(f"결과: {out['status']} — {out['message']}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="업무 묶음 근무")
    ap.add_argument("--duty-file", required=True)
    ap.add_argument("--values-file", default="")
    ap.add_argument("--ask-each-time", action="store_true")
    a = ap.parse_args()
    duty = json.loads(Path(a.duty_file).read_text(encoding="utf-8"))
    values = {}
    if a.values_file:   # 비밀번호가 들어 있을 수 있어 읽고 바로 지움
        vp = Path(a.values_file)
        values = json.loads(vp.read_text(encoding="utf-8"))
        vp.unlink(missing_ok=True)
    out = run_duty(duty, values, a.ask_each_time, log=lambda s: print(s, flush=True))
    print(f"DUTY_JSON={Path(out['run_dir']) / 'duty_result.json'}", flush=True)


if __name__ == "__main__":
    main()
