"""🔧 변수 고치기: 매크로의 입력 단계마다 '변수 / 고정'을 정하고, 변수 이름·설명·기본값 규칙·여러 단계 묶기를 고친다.

- 직접 고치기: 화면에서 단계마다 고정/변수, 변수 이름(같은 이름 = 하나로 묶음), 규칙, 설명을 정해 저장.
- AI에게 말해서 고치기: 요청 → AI 변경안(AI가 바꿀 수 있는 것은 위와 같은 항목뿐) → 화면에서 확인 → 적용.
  AI 응답도 직접 고치기와 같은 검사(normalize)를 거친다. 단계의 동작·대상·찾는 방법은 바꾸지 않는다.
- 비밀번호 칸은 언제나 변수('직접 입력'), 엑셀 입력 파일은 언제나 변수(파일 고르기). 로그인 정보 변수는 건드리지 않는다.
- 저장 전 매크로는 macros/_history/에 보관 → '↶ 이전 매크로'로 되돌림. 저장 뒤 매뉴얼 처리 순서도 맞춘다.
"""
import copy
import json
import re
import time

from analyzer.common import RECORDINGS_DIR, fill_prompt, load_prompt, read_json
from analyzer.variables import INPUT_ACTIONS
from runner.dates import guess_rule, is_valid_rule

from .macro_edit import VAR, EditError, _backup, _path, _txt, ensure_uids


def _clean(name: str) -> str:
    return re.sub(r"[\s{}=\"']+", "", str(name or ""))[:30]


def _rec_steps(m: dict) -> dict:
    """녹화 해석 단계 (번호 → 단계). 엑셀의 '변수 가능' 표시를 보려고 읽는다. 없으면 빈 dict."""
    p = RECORDINGS_DIR / m.get("id", "") / "steps.json"
    try:
        return {s["step"]: s for s in read_json(p)["steps"]}
    except Exception:
        return {}


def candidates(m: dict) -> list[dict]:
    """변수/고정을 정할 수 있는 단계 목록 (입력·선택, 엑셀 파일·필터값·채울 값 등)."""
    ensure_uids(m)
    rec = _rec_steps(m)
    vars_ = {v["name"]: v for v in m["variables"]}
    fixed = {f["step"]: f for f in m.get("fixed", [])}
    out = []
    for s in m["steps"]:
        val = str(s.get("value", ""))
        names = VAR.findall(val)
        rs = rec.get(s.get("rec_step"), {})
        if not (names or s["action"] in INPUT_ACTIONS or rs.get("variable_ok") or s["step"] in fixed):
            continue
        v = vars_.get(names[0]) if names else None
        if v and v.get("type") == "login":
            continue   # 저장된 로그인 정보로 채우는 칸은 여기서 고치지 않음
        pw = (s.get("locator") or {}).get("input_type") == "password" or bool((s.get("window") or {}).get("password")) \
            or (v is not None and (v.get("recorded_value") == "***" or "비밀번호" in v["name"]))
        is_file = (s.get("excel") or {}).get("op") == "open" or s["action"] == "파일 열기"
        # 녹화값: 변수면 그 변수의 녹화값을 넣어 본 값, 고정이면 지금 값
        shown = VAR.sub(lambda mt: str(vars_.get(mt.group(1), {}).get("recorded_value", "")), val) if names else val
        out.append({"step": s["step"], "uid": s["uid"], "action": s["action"], "target": s.get("target", ""),
                    "description": s.get("description", ""), "value": "" if pw else shown,
                    "var": names[0] if names else None, "password": pw, "file": is_file,
                    "reason": fixed.get(s["step"], {}).get("reason", "")})
    return out


def current_plan(m: dict) -> dict:
    """지금 매크로의 변수/고정 구성 (화면·AI에 보여 줄 형태)."""
    cands = candidates(m)
    in_c = {c["step"] for c in cands}
    variables = []
    for v in m["variables"]:
        if v.get("type") == "login":
            continue
        steps = [n for n in v.get("steps", []) if n in in_c]
        if steps:
            variables.append({"name": v["name"], "description": v.get("description", ""), "default_rule": v["default_rule"],
                              "steps": steps, **({"type": v["type"]} if v.get("type") else {})})
    fixed = [{"step": c["step"], "reason": c["reason"]} for c in cands if not c["var"]]
    return {"variables": variables, "fixed": fixed}


def view(mid: str) -> dict:
    """화면용: 고칠 수 있는 단계 + 지금 구성 + 규칙 목록."""
    from .macro_edit import rule_options
    m = read_json(_path(mid))
    return {"candidates": candidates(m), "plan": current_plan(m), "rule_options": rule_options(),
            "recorded_on": m.get("recorded_on", "")}


def normalize(m: dict, plan: dict, strict: bool) -> dict:
    """변경안을 검사·보정한다. strict(직접 고치기)는 틀리면 오류, 아니면(AI) 규칙으로 고쳐 넣는다."""
    from datetime import date
    cands = {c["step"]: c for c in candidates(m)}
    try:
        rec_on = date.fromisoformat(m.get("recorded_on", "")[:10])
    except ValueError:
        rec_on = date.today()
    taken = {v["name"] for v in m["variables"] if v.get("type") == "login"}
    used, claimed, variables, notes = set(taken), set(), [], []

    for vin in plan.get("variables") or []:
        if not isinstance(vin, dict):
            continue
        steps = []
        for n in vin.get("steps") or []:
            try:
                n = int(n)
            except (TypeError, ValueError):
                continue
            if n in cands and n not in claimed:
                steps.append(n)
        if not steps:
            continue
        files = [n for n in steps if cands[n]["file"]]
        if files and len(steps) > 1:   # 입력 파일 변수에는 다른 단계를 섞지 않음
            if strict:
                raise EditError("엑셀 입력 파일 단계는 다른 단계와 같은 변수로 묶을 수 없습니다.")
            steps = files[:1]
        claimed.update(steps)
        first = cands[steps[0]]
        name = _clean(vin.get("name")) or _clean(first["target"]) or "변수"
        if name in used:
            if strict:
                raise EditError(f"변수 이름 '{name}'이(가) 겹칩니다. 같은 값이면 같은 이름 한 줄로 묶어 주세요.")
            base, i = name, 2
            while name in used:
                name, i = f"{base}{i}", i + 1
        used.add(name)
        rule = str(vin.get("default_rule") or "").strip()
        if any(cands[n]["password"] for n in steps):
            rule = "직접 입력"
        elif first["file"]:
            rule = "recorded"
        elif not is_valid_rule(rule):
            if strict:
                raise EditError(f"'{name}' 기본값 규칙이 올바르지 않습니다 (예: recorded, today, today-1, month_start, 직접 입력).")
            rule = guess_rule(first["value"], rec_on) or "recorded"
        old = next((v for v in m["variables"] if v["name"] == first["var"]), None) if first["var"] else None
        rv = "***" if first["password"] else first["value"]
        if "recorded_value" in vin and strict and not first["password"] and not first["file"]:
            rv = str(vin["recorded_value"])[:500]
        var = {"name": name, "description": _txt(vin.get("description")) or (old or {}).get("description", "") or f"{first['target']} 값",
               "recorded_value": rv, "default_rule": rule, "steps": steps}
        if first["file"]:
            var["type"] = "file"
        variables.append(var)

    fixed = []
    reasons = {}
    for f in plan.get("fixed") or []:
        if isinstance(f, dict):
            try:
                reasons[int(f.get("step"))] = _txt(f.get("reason"), 120)
            except (TypeError, ValueError):
                pass
    for n, c in cands.items():
        if n in claimed:
            continue
        if c["password"] or c["file"]:   # 비밀번호·입력 파일은 고정이 될 수 없음
            if strict:
                raise EditError(f"{n}단계({c['target']})는 {'비밀번호' if c['password'] else '엑셀 입력 파일'}라서 고정값으로 바꿀 수 없습니다.")
            name = _clean(c["var"] or c["target"]) or "변수"
            while name in used:
                name += "2"
            used.add(name)
            variables.append({"name": name, "description": f"{c['target']} 값", "recorded_value": "***" if c["password"] else c["value"],
                              "default_rule": "직접 입력" if c["password"] else "recorded", "steps": [n],
                              **({"type": "file"} if c["file"] else {})})
            notes.append(f"{n}단계는 {'비밀번호' if c['password'] else '입력 파일'}라 변수로 둠")
            continue
        fixed.append({"step": n, "value": c["value"], "reason": reasons.get(n) or c["reason"] or "직접 고정으로 정함"})
    variables.sort(key=lambda v: v["steps"][0])
    return {"variables": variables, "fixed": fixed, "notes": notes}


def changes(m: dict, new: dict) -> list[str]:
    """지금 구성과 변경안을 비교해 사람이 읽을 변경 목록을 만든다."""
    cands = {c["step"]: c for c in candidates(m)}
    old = current_plan(m)
    old_by_step = {n: v for v in old["variables"] for n in v["steps"]}
    new_by_step = {n: v for v in new["variables"] for n in v["steps"]}
    out = []
    for n, c in cands.items():
        a, b = old_by_step.get(n), new_by_step.get(n)
        label = f"{n}단계 '{c['target']}'"
        if a and not b:
            out.append(f"{label}: 변수 '{a['name']}' → 고정값 '{c['value']}'")
        elif b and not a:
            out.append(f"{label}: 고정값 → 변수 '{b['name']}' (기본값 규칙 {b['default_rule']})")
    old_by_name = {v["name"]: v for v in old["variables"]}
    for v in new["variables"]:
        prev = next((o for o in old["variables"] if o["steps"] == v["steps"]), None) or old_by_name.get(v["name"])
        if not prev:
            continue
        if prev["name"] != v["name"]:
            out.append(f"변수 이름 '{prev['name']}' → '{v['name']}'")
        if prev["default_rule"] != v["default_rule"]:
            out.append(f"변수 '{v['name']}' 기본값 규칙 {prev['default_rule']} → {v['default_rule']}")
        if prev["steps"] != v["steps"] and set(prev["steps"]) & set(v["steps"]):
            out.append(f"변수 '{v['name']}'이(가) 쓰이는 단계 {prev['steps']} → {v['steps']}")
        if (prev.get("description") or "") != (v.get("description") or "") and v.get("description"):
            out.append(f"변수 '{v['name']}' 설명: {v['description']}")
    return list(dict.fromkeys(out))


def apply(mid: str, plan: dict, note: str = "", strict: bool = True) -> dict:
    """변경안을 매크로에 저장한다. 단계 값은 변수면 {{이름}}, 고정이면 녹화값(지금 값)으로."""
    p = _path(mid)
    m = read_json(p)
    ensure_uids(m)
    before = copy.deepcopy(m)
    new = normalize(m, plan, strict)
    diff = changes(m, new)
    step_var = {n: v["name"] for v in new["variables"] for n in v["steps"]}
    fixed_val = {f["step"]: f["value"] for f in new["fixed"]}
    for s in m["steps"]:
        if s["step"] in step_var:
            s["value"] = "{{" + step_var[s["step"]] + "}}"
        elif s["step"] in fixed_val:
            s["value"] = fixed_val[s["step"]]
    logins = [v for v in m["variables"] if v.get("type") == "login"]
    m["variables"] = sorted(new["variables"] + logins, key=lambda v: v["steps"][0])
    m["fixed"] = [{"step": f["step"], "value": "" if f["value"] == "***" else f["value"], "reason": f["reason"]} for f in new["fixed"]]
    m["edited_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    m["edit_note"] = _txt(note) or "변수 고치기"
    _backup(mid, before)
    p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    from app import criteria
    synced = criteria.sync_manual(mid, reason="변수 고치기 반영 전")
    return {"variables": len(new["variables"]), "fixed": len(new["fixed"]), "changes": diff, "notes": new["notes"],
            "manual_synced": synced}


def _keep_unmentioned(m: dict, raw: dict) -> dict:
    """AI가 빠뜨린 단계는 지금 구성 그대로 둔다 (빠뜨렸다고 고정으로 바뀌지 않게)."""
    def nums(xs):
        out = set()
        for x in xs or []:
            try:
                out.add(int(x))
            except (TypeError, ValueError):
                pass
        return out
    vs = [v for v in raw.get("variables") or [] if isinstance(v, dict)]
    fx = [f for f in raw.get("fixed") or [] if isinstance(f, dict)]
    said = set().union(*[nums(v.get("steps")) for v in vs]) | nums(f.get("step") for f in fx)
    cur = current_plan(m)
    for v in cur["variables"]:
        rest = [n for n in v["steps"] if n not in said]
        if not rest:
            continue
        same = next((x for x in vs if _clean(x.get("name")) == v["name"]), None)
        if same:
            same["steps"] = list(same.get("steps") or []) + rest
        else:
            vs.append({**v, "steps": rest})
    fx += [f for f in cur["fixed"] if f["step"] not in said]
    return {**raw, "variables": vs, "fixed": fx}


def ai_propose(mid: str, request: str) -> dict:
    """AI에게 말해서 고치기: 요청을 받아 변경안을 만든다 (저장하지 않음). 결과는 normalize로 검사·보정."""
    from analyzer.llm_client import generate_json
    request = _txt(request, 500)
    if not request:
        raise EditError("무엇을 고칠지 적어 주세요.")
    m = read_json(_path(mid))
    cands = candidates(m)
    if not cands:
        raise EditError("이 매크로에는 변수로 정할 수 있는 입력 단계가 없습니다.")
    view_steps = [{"step": c["step"], "action": c["action"], "target": c["target"], "description": c["description"],
                   "value": "***" if c["password"] else c["value"], "password": c["password"], "input_file": c["file"]} for c in cands]
    prompt = fill_prompt(load_prompt("variables_edit", "v1"), MACRO_NAME=m.get("name", ""), RECORDED_DATE=m.get("recorded_on", ""),
                         STEPS=view_steps, CURRENT=current_plan(m), REQUEST=request)
    raw = generate_json(prompt)
    if not isinstance(raw, dict):
        raise EditError("AI 응답을 이해하지 못했습니다. 다시 말해 보세요.")
    raw = _keep_unmentioned(m, raw)
    new = normalize(m, raw, strict=False)
    diff = changes(m, new)
    plan = {"variables": [{k: v[k] for k in ("name", "description", "default_rule", "steps")} for v in new["variables"]],
            "fixed": [{"step": f["step"], "reason": f["reason"]} for f in new["fixed"]]}
    return {"plan": plan, "changes": diff, "notes": new["notes"], "summary": _txt(raw.get("summary"), 300),
            "candidates": cands}
