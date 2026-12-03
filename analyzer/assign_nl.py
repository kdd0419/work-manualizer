"""말로 업무 지시 (2단계): 팀장의 말 → 어느 업무 묶음을, 어떤 값으로 할지 (업무 지시 창에 미리 채움).

AI는 고르고 채우기만 한다. 코드가 검사한다:
  - 업무 묶음 id가 직원의 것인지
  - 값 이름이 그 개별 업무에 있는지 (없는 이름·비밀번호·로그인 값은 버림)
  - 파일 값이 고를 수 있는 파일 목록에 있는지 (파일 이름만 말해도 목록에서 찾아 줌, 없으면 '확인 필요')
저장·결재는 하지 않는다. 팀장이 지시 창에서 확인하고 [결재 올리기]를 누른다.
"""
import json
from datetime import date

from .common import fill_prompt, load_prompt
from .josa import fix_josa
from .llm_client import INTERACTIVE_TIMEOUT, generate_json, last_model

WEEKDAY = "월화수목금토일"


def _duties_text(forms: list[dict]) -> str:
    out = []
    for f in forms:
        d = f["duty"]
        out.append(f"## 업무 묶음 id: {d['id']} · 이름: {d['name']} · 단계: " + " → ".join(st["name"] for st in d["steps"]))
        for r in f["runs"]:
            out.append(f"- 개별 업무 단계 id: {r['step']} · {r['name']}")
            for v in r["variables"]:
                if v.get("type") == "login" or v.get("secret"):
                    continue
                line = f"    · 값 '{v['name']}' ({v.get('description') or ''}) 지금 값: {v.get('default') or v.get('recorded_value') or ''}"
                if v.get("type") == "file":
                    files = [x for x in r.get("files", [])][:25]
                    line += " · 고를 수 있는 파일: " + "; ".join(f"{x['path']}" for x in files)
                out.append(line)
    return "\n".join(out)


def interpret(staff_name: str, text: str, forms: list[dict], today: date | None = None) -> dict:
    today = today or date.today()
    res = generate_json(fill_prompt(load_prompt("assign_nl"), TODAY=f"{today.isoformat()} ({WEEKDAY[today.weekday()]}요일)",
                                    STAFF=staff_name, TEXT=text[:1500], DUTIES=_duties_text(forms)),
                        timeout=INTERACTIVE_TIMEOUT + 10)
    return check(res if isinstance(res, dict) else {}, forms)


def check(res: dict, forms: list[dict]) -> dict:
    unclear = [fix_josa(str(u))[:200] for u in (res.get("unclear") or []) if str(u).strip()]
    by_id = {f["duty"]["id"]: f for f in forms}
    did = str(res.get("duty") or "")
    if did not in by_id:
        return {"duty": "", "note": "", "values": {}, "unclear": unclear,
                "message": fix_josa(str(res.get("message") or "말씀하신 일과 맞는 담당 업무 묶음을 찾지 못했습니다.")), "model": last_model()}
    values = {}
    for r in by_id[did]["runs"]:
        given = (res.get("values") or {}).get(r["step"]) or {}
        if not isinstance(given, dict):
            continue
        vars_ = {v["name"]: v for v in r["variables"]}
        for k, val in given.items():
            v = vars_.get(k)
            if not v or v.get("type") == "login" or v.get("secret") or val in (None, ""):
                continue
            val = str(val).strip()
            if v.get("type") == "file":   # 목록에 있는 파일만 (이름만 말해도 찾아 줌)
                files = r.get("files", [])
                hit = next((x["path"] for x in files if x["path"] == val), None) \
                    or next((x["path"] for x in files if val and (val in x["path"] or val in x["name"])), None)
                if not hit:
                    unclear.append(f"'{r['name']}'의 {k}: '{val}' 파일을 목록에서 찾지 못했습니다. 지시 창에서 골라 주세요.")
                    continue
                val = hit
            values.setdefault(r["step"], {})[k] = val
    return {"duty": did, "note": fix_josa(str(res.get("note") or ""))[:100], "values": values, "unclear": unclear,
            "message": fix_josa(str(res.get("message") or ""))[:300], "model": last_model()}
