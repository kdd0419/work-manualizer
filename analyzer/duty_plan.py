"""말로 설명 → 업무 묶음 초안 (구조 변경 E).

팀장의 설명과 '만들어 둔 개별 업무(매크로) 목록'을 AI에게 주고, 단계(run·calc·ai·approve·output)로 나눈 초안을 받는다.
- 목록에 맞는 업무가 없으면 그 단계는 macro 없이 missing(필요한 업무 설명)으로 남긴다 → 화면에서 '녹화'나 '말로 만들기'로 채움
- 코드가 초안을 검사·보정한다 (없는 매크로 id, 뒤 단계 참조, 모르는 계산 도구는 고치거나 빼고 notes에 적음)
- 저장하지 않는다. 화면의 🧩 조립 편집기에 채워 팀장이 고친 뒤 저장한다.
"""
import json
from pathlib import Path

from .common import MACROS_DIR, fill_prompt, load_prompt, read_json
from .josa import fix_josa
from .llm_client import generate_json, last_model

STEP_TYPES = ("run", "calc", "ai", "approve", "output")


def _outputs_hint(m: dict) -> str:
    """이 업무가 만드는 표의 열 (AI가 계산 단계에서 열 이름을 맞게 쓰도록)."""
    cols = []
    for st in m.get("steps", []):
        if st.get("action") == "수집":
            cols.append(f"표 '{st['collect']['name']}' 열: {', '.join(c for c in st['collect']['columns'] if c)}")
        if st.get("action") == "계산":
            cols.append(f"계산 결과 표 '{st['calc']['as']}'")
        ex = st.get("excel") or {}
        if ex.get("header") and len(cols) < 3:
            cols.append(f"엑셀 열 '{ex['header']}' 사용")
    if m.get("kind") == "excel":
        hdrs = sorted({(s.get("excel") or {}).get("header") for s in m.get("steps", []) if (s.get("excel") or {}).get("header")})
        if hdrs:
            cols = [f"엑셀 결과 파일 (열 예: {', '.join(hdrs[:8])})"]
    downloads = [s for s in m.get("steps", []) if s.get("action") == "다운로드"]
    if downloads:
        cols.append("파일 다운로드 (CSV·엑셀)")
    return " / ".join(cols)[:300] or "(결과 형태 정보 없음)"


def catalog() -> list[dict]:
    out = []
    for p in sorted(MACROS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        if p.stem.startswith("eval_"):
            continue
        m = read_json(p)
        out.append({
            "id": p.stem, "name": m.get("name") or p.stem, "kind": m.get("kind", "web"),
            "what": fix_josa(m.get("goal") or " → ".join(fix_josa(s.get("description", "")) for s in m.get("steps", [])[:6]))[:300],
            "inputs": [v["name"] + ("(파일)" if v.get("type") == "file" else "") for v in m.get("variables", []) if v.get("type") != "login"],
            "outputs": _outputs_hint(m),
        })
    return out


def plan(description: str) -> dict:
    cat = catalog()
    lines = [f"- id: {c['id']} | 이름: {c['name']} | 종류: {'엑셀' if c['kind'] == 'excel' else '웹'} | 하는 일: {c['what']}"
             f" | 입력: {', '.join(c['inputs']) or '없음'} | 결과: {c['outputs']}" for c in cat]
    res = generate_json(fill_prompt(load_prompt("duty_plan"), DESCRIPTION=description[:3000],
                                    MACROS="\n".join(lines) or "(아직 없음 — 필요한 개별 업무는 모두 missing으로)"), timeout=90)
    res = res if isinstance(res, dict) else {}
    return clean(res, {c["id"]: c for c in cat}, model=last_model())


def clean(res: dict, cat: dict, model: str = "") -> dict:
    """AI 초안 검사·보정."""
    from runner import calc
    notes = [fix_josa(str(n))[:200] for n in (res.get("notes") or []) if str(n).strip()]
    steps, ids, names = [], {}, {}
    for i, st in enumerate(res.get("steps") or [], 1):
        if not isinstance(st, dict) or st.get("type") not in STEP_TYPES:
            continue
        sid = f"s{len(steps) + 1}"
        ids[str(st.get("id") or sid)] = sid
        c = {"id": sid, "type": st["type"], "name": fix_josa(str(st.get("name") or f"{len(steps) + 1}단계"))[:40]}
        names[sid] = c["name"]
        ref = lambda x, me=sid: (ids.get(str(x)) if x and ids.get(str(x)) not in (None, me) else None)  # noqa: E731  (앞 단계만)
        if st["type"] == "run":
            mid = str(st.get("macro") or "")
            if mid in cat:
                c["macro"] = mid
                takes_file = any(x.endswith("(파일)") for x in cat[mid]["inputs"])
                if ref(st.get("input_from")) and takes_file:
                    c["input_from"] = ref(st.get("input_from"))
                elif takes_file and steps and steps[-1]["type"] == "run" and steps[-1].get("macro"):
                    # 입력 파일을 받는 업무 바로 앞이 결과 파일을 만드는 업무면 이어 준다 (팀장이 확인)
                    c["input_from"] = steps[-1]["id"]
                    notes.append(f"'{c['name']}'의 입력 파일에 앞 단계 '{steps[-1]['name']}' 결과를 넣도록 이었습니다. 맞는지 확인하세요.")
            else:
                c["macro"] = ""
                c["missing"] = fix_josa(str(st.get("missing") or st.get("name") or "필요한 개별 업무"))[:200]
                if mid:
                    notes.append(f"'{c['name']}': AI가 없는 업무 id({mid})를 써서 비워 두었습니다.")
        elif st["type"] == "calc":
            c["input"] = ref(st.get("input")) or ""
            p = calc.normalize(st.get("plan") or [])
            known = [x for x in p if isinstance(x, dict) and x.get("op") in calc.OPS]
            if len(known) != len(p):
                notes.append(f"'{c['name']}': 모르는 계산 도구를 빼서 계산 방식을 다시 정해야 합니다.")
            for x in known:   # 표 이름은 단계 이름으로
                if x["op"] == "append":
                    x["tables"] = [names.get(ids.get(str(t)), t) for t in x.get("tables", [])]
                if x["op"] == "join":
                    x["table"] = names.get(ids.get(str(x.get("table"))), x.get("table"))
            c["plan"] = known
        elif st["type"] == "ai":
            c["instruction"] = fix_josa(str(st.get("instruction") or ""))[:2000]
            c["inputs"] = [ref(x) for x in (st.get("inputs") or []) if ref(x)]
        elif st["type"] == "approve":
            c["message"] = fix_josa(str(st.get("message") or "여기까지 결과를 확인하고 계속할까요?"))[:300]
        elif st["type"] == "output":
            c["kind"] = st.get("kind") if st.get("kind") in ("excel", "pdf", "both") else "excel"
            c["include"] = [ref(x) for x in (st.get("include") or []) if ref(x)]
        steps.append(c)
    missing = [s for s in steps if s["type"] == "run" and not s.get("macro")]
    return {"name": fix_josa(str(res.get("name") or "새 업무 묶음"))[:40], "steps": steps, "notes": notes,
            "missing": len(missing), "model": model}
