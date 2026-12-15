"""📋 판단 기준 ↔ 매크로 ↔ 매뉴얼 자동 반영 (AI 없이).

판단 기준 하나 = {"text": 사람이 읽는 설명, "uid": 연결한 매크로 단계(없으면 설명만), "action": 반영 방법, "value": 값}
  반영 방법: note(설명만) · value(그 단계 값 정하기) · skip(그 단계 건너뛰기) · wait(그 단계 뒤 기다리기)
저장: recordings/<id>/criteria.json — 처음 열 때 매뉴얼의 '## 판단 기준' 줄들을 '설명만' 항목으로 가져온다.

반영:
  - 판단 기준을 저장하면 연결한 단계에 값·건너뛰기·기다리기를 넣는다 (판단 기준이 넣은 건너뛰기·기다리기는
    표시(skip_by·wait_by)를 남겨, 그 기준을 지우면 같이 풀린다. 값은 지워도 되돌리지 않는다).
  - 매크로가 바뀌면(매크로 고치기·되돌리기·판단 기준) 매뉴얼의 '## 처리 순서'와 '## 판단 기준'을 매크로에 맞춰 다시 쓴다.
    나머지 섹션(목적·준비물·주의사항 등)은 건드리지 않고, 바꾸기 전 매뉴얼은 이전 버전으로 보관한다.
"""
import json
import os
import re
import time
from pathlib import Path

from analyzer.common import MACROS_DIR, MANUALS_DIR, RECORDINGS_DIR, read_json

ACTIONS = {"note": "설명만", "value": "값 정하기", "skip": "건너뛰기", "wait": "뒤에 기다리기"}
BY = "판단 기준"
VAR = re.compile(r"\{\{(.+?)\}\}")


class CriteriaError(ValueError):
    """사용자에게 그대로 보여 줄 오류."""


def _rec(rid: str) -> Path:
    d = RECORDINGS_DIR / rid
    if not rid or "/" in rid or "\\" in rid or ".." in rid or not (d / "events.json").exists():
        raise CriteriaError("녹화를 찾을 수 없습니다.")
    return d


def _macro(rid: str) -> dict | None:
    p = MACROS_DIR / f"{rid}.json"
    if not p.exists():
        return None
    from app.macro_edit import ensure_uids
    m = read_json(p)
    if ensure_uids(m):
        p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    return m


def _section(md: str, title: str) -> tuple[int, int] | None:
    """'## 제목' 섹션의 (내용 시작, 끝) 위치."""
    m = re.search(rf"^## {re.escape(title)}\s*\n", md, re.M)
    if not m:
        return None
    nxt = re.search(r"^## ", md[m.end():], re.M)
    return m.end(), m.end() + (nxt.start() if nxt else len(md) - m.end())


def _replace_section(md: str, title: str, body: str, before: str = "주의사항") -> str:
    sec = _section(md, title)
    block = body.rstrip("\n") + "\n\n"
    if sec:
        return md[:sec[0]] + block + md[sec[1]:]
    m = re.search(rf"^## {re.escape(before)}", md, re.M)
    new = f"## {title}\n{block}"
    return md[:m.start()] + new + md[m.start():] if m else md.rstrip("\n") + "\n\n" + new


# ------------------------------------------------------------------ 판단 기준 목록

def load(rid: str) -> dict:
    d = _rec(rid)
    f = d / "criteria.json"
    if f.exists():
        items = read_json(f).get("items", [])
    else:   # 처음: 매뉴얼에 이미 있는 판단 기준 줄을 '설명만'으로 가져온다
        items = []
        mp = MANUALS_DIR / f"{rid}.md"
        if mp.exists():
            md = mp.read_text(encoding="utf-8")
            sec = _section(md, "판단 기준")
            if sec:
                for line in md[sec[0]:sec[1]].splitlines():
                    t = re.sub(r"\s*\*\(자동 실행:.*?\)\*\s*$", "", line.strip()[2:]).strip() if line.strip().startswith("- ") else ""
                    if t and t != "(없음)":
                        items.append({"text": t, "uid": "", "action": "note", "value": ""})
    m = _macro(rid)
    steps = []
    for s in (m or {}).get("steps", []):
        var = VAR.search(str(s.get("value", "")))
        op = (s.get("excel") or {}).get("op")
        allowed = ["note", "skip"] if op not in ("open", "save") else ["note"]
        if m.get("kind") != "excel" and s["action"] in ("입력", "선택", "이동", "대기"):
            allowed.append("value")
        if m.get("kind") != "excel":
            allowed.append("wait")
        steps.append({"uid": s["uid"], "step": s["step"], "action": s["action"], "description": s.get("description", ""),
                      "value": s.get("value", ""), "var": var.group(1) if var else "", "allowed": allowed,
                      "secret": bool(var and "비밀번호" in var.group(1)) or s.get("locator", {}).get("input_type") == "password"})
    return {"items": items, "steps": steps, "has_macro": m is not None, "kind": (m or {}).get("kind", "web"),
            "has_manual": (MANUALS_DIR / f"{rid}.md").exists(), "actions": ACTIONS}


def save(rid: str, raw_items: list) -> dict:
    d = _rec(rid)
    m = _macro(rid)
    by_uid = {s["uid"]: s for s in (m or {}).get("steps", [])}
    allowed = {s["uid"]: s["allowed"] for s in load(rid)["steps"]}
    items, notes = [], []
    for it in raw_items or []:
        if not isinstance(it, dict):
            continue
        text = " ".join(str(it.get("text", "")).split())[:300]
        uid = str(it.get("uid") or "")
        action = it.get("action") if it.get("action") in ACTIONS else "note"
        value = str(it.get("value", ""))[:500]
        if not text and action == "note":
            continue
        if uid and uid not in by_uid:
            raise CriteriaError("연결한 단계가 매크로에 없습니다. 화면을 새로 고친 뒤 다시 하세요.")
        if not uid:
            action = "note"
        if action != "note" and action not in allowed.get(uid, []):
            raise CriteriaError(f"{by_uid[uid]['step']}단계에는 '{ACTIONS[action]}'을(를) 쓸 수 없습니다.")
        if action == "wait":
            try:
                value = f"{min(max(float(value), 0.5), 60):g}"
            except ValueError:
                raise CriteriaError("'뒤에 기다리기'는 초를 숫자로 입력하세요.")
        if action == "value" and VAR.search(value):
            raise CriteriaError("값에는 {{ }}를 쓸 수 없습니다.")
        if not text:   # 설명을 비우면 단계 이름으로 채운다 (번호는 순서를 바꾸면 달라지므로 쓰지 않음)
            name = by_uid[uid].get("target") or by_uid[uid].get("description", "")
            text = {"value": f"'{name}' 값은 '{value}'로 한다", "skip": f"'{name}' 단계는 하지 않는다",
                    "wait": f"'{name}' 단계 뒤에 {value}초 기다린다"}[action]
        items.append({"text": text, "uid": uid, "action": action, "value": value})

    if m is not None:   # 매크로에 반영
        from app.macro_edit import _backup
        before = json.dumps(m, ensure_ascii=False, sort_keys=True)
        for s in m["steps"]:   # 판단 기준이 넣었던 건너뛰기·기다리기는 일단 풀고 다시 넣는다
            if s.get("skip_by") == BY:
                s.pop("skip", None), s.pop("skip_by", None)
            if s.get("wait_by") == BY:
                s.pop("wait_after", None), s.pop("wait_by", None)
        variables = {v["name"]: v for v in m["variables"]}
        for it in items:
            s = by_uid.get(it["uid"])
            if not s or it["action"] == "note":
                continue
            if it["action"] == "skip":
                s["skip"], s["skip_by"] = True, BY
                notes.append(f"{s['step']}단계 건너뛰기")
            elif it["action"] == "wait":
                s["wait_after"], s["wait_by"] = float(it["value"]), BY
                notes.append(f"{s['step']}단계 뒤 {it['value']}초 기다리기")
            elif it["action"] == "value":
                var = VAR.search(str(s.get("value", "")))
                if var and var.group(1) in variables:   # 변수 단계: 기본값을 이 값으로 (실행 때 바꿀 수는 있음)
                    v = variables[var.group(1)]
                    v["recorded_value"], v["default_rule"] = it["value"], "recorded"
                    notes.append(f"{s['step']}단계 변수 '{v['name']}' 기본값 '{it['value']}'")
                else:
                    s["value"] = it["value"]
                    notes.append(f"{s['step']}단계 값 '{it['value']}'")
        if json.dumps(m, ensure_ascii=False, sort_keys=True) != before:
            p = MACROS_DIR / f"{rid}.json"
            _backup(rid, read_json(p))
            m["edited_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            m["edit_note"] = "판단 기준 반영"
            p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "criteria.json").write_text(json.dumps({"items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    synced = sync_manual(rid, reason="판단 기준 반영 전")
    return {"items": len(items), "macro_changes": notes, "manual_synced": synced}


# ------------------------------------------------------------------ 매뉴얼에 맞추기

def _blank(p: Path) -> bool:
    from analyzer.manual import _blank_shot
    return _blank_shot(p)


def _steps_md(rid: str, m: dict) -> str:
    d = RECORDINGS_DIR / rid
    rec_steps = {}
    if (d / "steps.json").exists():
        rec_steps = {s["step"]: s for s in read_json(d / "steps.json").get("steps", [])}
    shot_base = os.path.relpath(d, MANUALS_DIR).replace("\\", "/")
    variables = {v["name"]: v for v in m.get("variables", [])}
    styled = {}   # 📚 배경지식에 맞춰 AI가 다시 쓴 단계 설명 (녹화 단계 번호 → {orig, text})
    if (d / "manual_steps.json").exists():
        try:
            styled = read_json(d / "manual_steps.json")
        except Exception:
            styled = {}
    lines = []
    for s in m["steps"]:
        st = styled.get(str(s.get("rec_step"))) if s.get("rec_step") else None
        if st and s.get("description") == st.get("orig"):   # 매크로에서 설명을 직접 고치지 않았으면 다시 쓴 설명을 유지
            s = {**s, "description": st["text"]}
        detail = []
        val = str(s.get("value", ""))
        var = VAR.search(val)
        if var:
            v = variables.get(var.group(1), {})
            secret = "비밀번호" in var.group(1) or v.get("recorded_value") == "***" or v.get("default_rule") == "직접 입력"
            detail.append("값: 실행할 때 입력" if secret else f"값: `{v.get('recorded_value', '')}` (실행할 때 바꿀 수 있음)")
        elif val and (s["action"] in ("입력", "선택", "이동", "대기") or s.get("excel")):
            detail.append(f"값: `{val}`")
        if s.get("changes_data"):
            detail.append("**데이터 변경 단계**")
        if s.get("wait_after"):
            detail.append(f"이 단계 뒤 {s['wait_after']:g}초 기다림")
        if s.get("skip"):
            detail.append("*자동 실행에서는 건너뜀*")
        lines.append(f"{s['step']}. **{s.get('description', '')}** ({s['action']} · {s.get('target', '')})"
                     + (f"  \n    {' · '.join(detail)}" if detail else ""))
        shot = (rec_steps.get(s.get("rec_step")) or {}).get("screenshot") if s.get("rec_step") else ""
        if shot and not _blank(d / shot):
            lines.append(f"\n    ![{s['step']}단계]({shot_base}/{shot})\n")
    return "\n".join(lines)


def _criteria_md(items: list, m: dict | None) -> str:
    by_uid = {s["uid"]: s for s in (m or {}).get("steps", [])}
    out = []
    for it in items:
        s = by_uid.get(it.get("uid"))
        tail = ""
        if s and it["action"] != "note":
            how = {"value": f"값 '{it['value']}'", "skip": "건너뜀", "wait": f"뒤에 {it['value']}초 기다림"}[it["action"]]
            tail = f" *(자동 실행: {s['step']}단계 {how})*"
        elif s:
            tail = f" *({s['step']}단계 관련)*"
        out.append(f"- {it['text']}{tail}")
    return "\n".join(out) or "- (없음)"


def sync_manual(rid: str, reason: str = "자동 반영 전") -> bool:
    """매크로·판단 기준에 맞춰 매뉴얼의 '처리 순서'·'판단 기준'을 다시 쓴다. 바꿨으면 True."""
    mp = MANUALS_DIR / f"{rid}.md"
    d = RECORDINGS_DIR / rid
    if not mp.exists() or not (d / "events.json").exists():
        return False
    md = mp.read_text(encoding="utf-8")
    new = md
    m = _macro(rid)
    from analyzer.josa import fix_josa
    if m is not None and _section(new, "처리 순서"):
        new = _replace_section(new, "처리 순서", fix_josa(_steps_md(rid, m)))
    if (d / "criteria.json").exists():
        new = _replace_section(new, "판단 기준", fix_josa(_criteria_md(read_json(d / "criteria.json").get("items", []), m)))
    if new == md:
        return False
    from analyzer.manual import backup_manual
    backup_manual(rid, reason)
    mp.write_text(new, encoding="utf-8")
    return True
