"""✏️ 매크로 고치기 (AI 없이 직접): 단계 설명·값·순서·건너뛰기·기다리기·찾는 방법, 단계 추가·삭제, 변수 이름·기본값.

- 원래 단계는 번호(orig)로 받아 서버의 원본에서 고친다 (화면이 보낸 찾는 방법·엑셀 정보를 그대로 믿지 않음).
- 새 단계(웹 매크로만): 클릭(보이는 글자로 찾기) · 입력(칸 이름으로 찾기) · 이동(주소) · 대기(초).
- 엑셀 매크로: 파일 열기·저장 단계는 지우거나 옮길 수 없고, 값은 바꾸지 않는다 (작업 규칙이 엑셀 정보에 들어 있음).
- 고치기 전 매크로는 macros/_history/<id>/에 보관 (최근 20개) — '↶ 이전 매크로'로 되돌림.
"""
import copy
import json
import re
import time
from pathlib import Path

from analyzer.common import MACROS_DIR, read_json
from runner.dates import RULES, is_valid_rule

HIST = MACROS_DIR / "_history"
MAX_HIST = 20
NEW_ACTIONS = ("클릭", "입력", "이동", "대기")
VAR = re.compile(r"\{\{(.+?)\}\}")


class EditError(ValueError):
    """사용자에게 그대로 보여 줄 오류."""


def _path(mid: str) -> Path:
    p = MACROS_DIR / f"{mid}.json"
    if not mid or "/" in mid or "\\" in mid or ".." in mid or not p.exists():
        raise EditError("매크로를 찾을 수 없습니다.")
    return p


def _txt(v, n: int = 200) -> str:
    return " ".join(str(v or "").split())[:n]


def history_count(mid: str) -> int:
    d = HIST / mid
    return len(list(d.glob("*.json"))) if d.exists() else 0


def _backup(mid: str, macro: dict) -> None:
    d = HIST / mid
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns() % 10**6:06d}.json").write_text(
        json.dumps(macro, ensure_ascii=False, indent=2), encoding="utf-8")
    for old in sorted(d.glob("*.json"))[:-MAX_HIST]:
        old.unlink()


def _new_step(sin: dict) -> dict:
    a = sin.get("action")
    if a not in NEW_ACTIONS:
        raise EditError("추가할 단계 종류를 고르세요 (클릭·입력·이동·대기).")
    s = {"action": a, "value": "", "changes_data": False, "page_url": "", "locator": {}, "added": True}
    if a == "클릭":
        text = _txt(sin.get("text"), 80)
        if not text:
            raise EditError("새 '클릭' 단계: 누를 버튼·메뉴에 보이는 글자를 입력하세요.")
        s.update(target=text, locator={"text": text, "tag": ""}, description=_txt(sin.get("description")) or f"'{text}'을(를) 클릭한다")
    elif a == "입력":
        label = _txt(sin.get("label"), 80)
        if not label:
            raise EditError("새 '입력' 단계: 입력 칸 이름(칸 옆 글자)을 입력하세요.")
        s.update(target=label, value=str(sin.get("value", ""))[:500], locator={"label": label, "tag": ""},
                 description=_txt(sin.get("description")) or f"'{label}'에 값을 입력한다")
    elif a == "이동":
        url = str(sin.get("value", "")).strip()
        if not re.match(r"^https?://", url):
            raise EditError("새 '이동' 단계: http:// 또는 https:// 로 시작하는 주소를 입력하세요.")
        s.update(target="주소 이동", value=url[:500], description=_txt(sin.get("description")) or "지정한 주소로 이동한다")
    else:
        try:
            sec = float(sin.get("value", 1))
        except (TypeError, ValueError):
            raise EditError("새 '대기' 단계: 기다릴 초를 숫자로 입력하세요.")
        sec = min(max(sec, 0.5), 60)
        s.update(target=f"{sec:g}초", value=f"{sec:g}", description=_txt(sin.get("description")) or f"{sec:g}초 기다린다")
    return s


def ensure_uids(m: dict) -> bool:
    """예전 매크로: 단계 표시(uid)·녹화 단계 번호(rec_step)가 없으면 붙인다. 바뀌었으면 True."""
    changed = False
    for s in m["steps"]:
        if not s.get("uid"):
            s["uid"] = f"s{s['step']}"
            if not m.get("edited_at") and not s.get("added"):
                s["rec_step"] = s["step"]   # 한 번도 안 고친 매크로는 녹화 단계 번호와 같음
            changed = True
    return changed


def apply_edit(mid: str, body: dict) -> dict:
    p = _path(mid)
    m = read_json(p)
    ensure_uids(m)
    excel = m.get("kind") == "excel"
    window = m.get("kind") == "window"
    orig = {s["step"]: s for s in m["steps"]}
    rows = body.get("steps")
    if not isinstance(rows, list) or not rows:
        raise EditError("단계가 하나 이상 있어야 합니다.")

    # 변수: 이름·설명·기본값 규칙·녹화값
    var_by = {v["name"]: v for v in m["variables"]}
    rename, edited = {}, {}
    used: set[str] = set()
    for vin in body.get("variables") or []:
        v = var_by.get(vin.get("orig_name"))
        if not v:
            continue
        name = re.sub(r"[\s{}=\"']+", "", str(vin.get("name") or v["name"]))[:30] or v["name"]
        if name in used:
            raise EditError(f"변수 이름 '{name}'이(가) 겹칩니다.")
        used.add(name)
        nv = copy.deepcopy(v)
        nv.update(name=name, description=_txt(vin.get("description", v.get("description", ""))))
        rule = str(vin.get("default_rule", v["default_rule"])).strip()
        if v.get("type") not in ("file", "login"):
            if not is_valid_rule(rule):
                raise EditError(f"'{name}' 기본값 규칙이 올바르지 않습니다 (예: recorded, today, today-1, 직접 입력).")
            nv["default_rule"] = rule
            if "recorded_value" in vin and v.get("recorded_value") != "***":
                nv["recorded_value"] = str(vin["recorded_value"])[:500]
        rename[v["name"]] = name
        edited[v["name"]] = nv
    for v in m["variables"]:
        if v["name"] not in edited:
            if v["name"] in used:
                raise EditError(f"변수 이름 '{v['name']}'이(가) 겹칩니다.")
            used.add(v["name"])

    # 단계
    out, seen = [], set()
    for sin in rows:
        if not isinstance(sin, dict):
            continue
        if sin.get("orig") is None:
            if excel:
                raise EditError("엑셀 매크로에는 단계를 추가할 수 없습니다 (다시 녹화하세요).")
            if window and sin.get("action") != "대기":
                raise EditError("창 녹화 매크로에는 '대기' 단계만 추가할 수 있습니다 (다른 동작은 다시 녹화하세요).")
            s = _new_step(sin)
            s["uid"] = f"n{time.time_ns() % 10**12:x}{len(out)}"
        else:
            try:
                n = int(sin["orig"])
            except (TypeError, ValueError):
                raise EditError("단계 정보가 올바르지 않습니다. 화면을 새로 고친 뒤 다시 하세요.")
            if n not in orig or n in seen:
                raise EditError("단계 정보가 올바르지 않습니다. 화면을 새로 고친 뒤 다시 하세요.")
            seen.add(n)
            s = copy.deepcopy(orig[n])
            if sin.get("description") is not None:
                s["description"] = _txt(sin["description"]) or s["description"]
            op = (s.get("excel") or {}).get("op")
            if not excel:
                if "value" in sin and s["action"] in ("입력", "선택", "이동", "대기"):
                    s["value"] = str(sin["value"])[:500]
                s["changes_data"] = bool(sin.get("changes_data", s.get("changes_data")))
                loc = sin.get("locator")
                if isinstance(loc, dict) and window:   # 창 녹화: 찾는 방법 = 대상 이름·자동화 id
                    el = s.setdefault("window", {}).setdefault("element", {})
                    if "text" in loc:
                        el["name"] = str(loc["text"] or "").strip()[:120]
                    if "id" in loc:
                        el["automation_id"] = str(loc["id"] or "").strip()[:120]
                elif isinstance(loc, dict):
                    for k in ("text", "selector", "id", "label"):
                        if k in loc:
                            s.setdefault("locator", {})[k] = str(loc[k] or "").strip()[:300]
            s["skip"] = bool(sin.get("skip")) and op not in ("open", "save")
        if not excel:
            try:
                w = float(sin.get("wait_after") or 0)
            except (TypeError, ValueError):
                w = 0
            s["wait_after"] = min(max(w, 0), 60) or 0
            if not s["wait_after"]:
                s.pop("wait_after", None)
        if not s.get("skip"):
            s.pop("skip", None)
        out.append(s)
    if excel:
        ops = [(s.get("excel") or {}).get("op") for s in out]
        if "open" in [(s.get("excel") or {}).get("op") for s in m["steps"]] and (not ops or ops[0] != "open"):
            raise EditError("엑셀 매크로의 '파일 열기'는 맨 앞에 있어야 합니다 (지우거나 옮길 수 없음).")
        if "save" in [(s.get("excel") or {}).get("op") for s in m["steps"]] and ops[-1] != "save":
            raise EditError("엑셀 매크로의 '저장'은 맨 뒤에 있어야 합니다 (지우거나 옮길 수 없음).")
    if not [s for s in out if not s.get("skip")]:
        raise EditError("실행할 단계가 하나도 없습니다.")

    for i, s in enumerate(out, 1):
        s["step"] = i
        s["value"] = VAR.sub(lambda mt: "{{" + rename.get(mt.group(1), mt.group(1)) + "}}", str(s.get("value", "")))
    variables = []
    for v in m["variables"]:
        nv = edited.get(v["name"], copy.deepcopy(v))
        nv["steps"] = [s["step"] for s in out if "{{" + nv["name"] + "}}" in s.get("value", "")]
        if nv["steps"]:
            variables.append(nv)
    known = {v["name"] for v in variables}
    for s in out:
        for name in VAR.findall(s.get("value", "")):
            if name not in known:
                raise EditError(f"{s['step']}단계 값에 없는 변수 {{{{{name}}}}}가 있습니다. 중괄호를 지우거나 변수 이름을 확인하세요.")

    _backup(mid, read_json(p))
    m["steps"], m["variables"] = out, variables
    m["edited_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    m["edit_note"] = _txt(body.get("note"))
    p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    from app import criteria   # 매크로가 바뀌면 매뉴얼의 처리 순서·판단 기준도 맞춘다
    synced = criteria.sync_manual(mid, reason="매크로 고치기 반영 전")
    # 값을 직접 바꿔 더 쓰이지 않게 된 변수 (화면에 알려 줌)
    return {"steps": len(out), "variables": len(variables), "removed_vars": [n for n in var_by if rename.get(n, n) not in known],
            "manual_synced": synced}


def undo(mid: str) -> None:
    p = _path(mid)
    d = HIST / mid
    hist = sorted(d.glob("*.json")) if d.exists() else []
    if not hist:
        raise EditError("되돌릴 이전 매크로가 없습니다.")
    p.write_text(hist[-1].read_text(encoding="utf-8"), encoding="utf-8")
    hist[-1].unlink()
    from app import criteria
    criteria.sync_manual(mid, reason="이전 매크로로 되돌리기 전")


def rule_options() -> list[str]:
    return [r for r in RULES if r not in ("today-N", "today+N")] + ["today-1", "today+1", "today-7"]
