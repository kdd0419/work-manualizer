"""업무 묶음 근무 (구조 변경 B): 직원이 맡은 업무 묶음의 단계를 차례로 처리하고, 결과를 다음 단계로 넘긴다.

단계 종류 (steps[].type)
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

from . import calc
from .common import ROOT

RUNS = ROOT / "runs"
APPROVAL_TIMEOUT = 12 * 3600   # 결재를 최대 12시간 기다림
STEP_KIND = {"run": "▶ 개별 업무", "calc": "🧮 계산·합치기", "ai": "🤖 AI에게 시키기", "approve": "📝 팀장 확인", "output": "📦 결과물"}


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
        for i, st in enumerate(steps, 1):
            log(f"[단계 {i}/{total}] {STEP_KIND.get(st['type'], st['type'])} · {st['name']}")
            try:
                if st["type"] == "run":
                    r = step_run(st, results, (values or {}).get(st["id"]), run_dir, ask_each, log)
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
                ch = ask_leader(run_dir, st, f"'{st['name']}' 단계가 실패했습니다 ({r.get('message', '')[:120]}). 나머지 단계로 계속할까요?",
                                ["나머지로 계속", "멈춤"], "", log)
                if ch != "나머지로 계속":
                    raise DutyStop(f"'{st['name']}' 단계 실패 후 팀장님이 멈추라고 했습니다.")
                del results[st["id"]]   # 실패한 단계 결과는 다음 단계에 넘기지 않음
        failed = [s["name"] for s in out["steps"] if s["status"] != "done"]
        out["message"] = (f"{total}단계를 모두 마쳤습니다." if not failed
                          else f"{total}단계 중 {', '.join(failed)}은(는) 빠진 채로 마쳤습니다.")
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
