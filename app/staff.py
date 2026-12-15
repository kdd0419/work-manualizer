"""AI 직원 현황판: 직원 = 업무 묶음 여러 개를 맡은 담당자 (구조 변경 C).

직원 staff/<id>.json
  {id, name, avatar, role, hired, confirm_daily, ask_each_time, status, task, history,
   duties: [업무 묶음]}
업무 묶음 (runner.duty 형식)
  {id, name, verified, source, steps: [{id, type: run|calc|ai|approve|output, name, ...}]}
예전 직원(매크로 1개)은 읽을 때 '개별 업무 1개짜리 묶음'으로 자동 변환된다.

상태
  idle 대기 · pending 시작 결재 대기 · working 근무 중 · asking 근무 중 결재 대기(중간 결재)
  done 완료 · partial 일부 빠짐 · stopped 멈춤 · failed 실패
결재 규칙
  - 첫 근무 전(검증 전) 묶음은 항상 시작 전 결재
  - 검증된 묶음: confirm_daily=True(기본)면 "오늘 수행할까요?" 결재 한 번, False면 바로 시작
  - 근무 중: 개별 업무가 실패하면 '나머지로 계속할까요?', ask_each_time이면 데이터 변경 단계마다 결재
해고하면 직원 정보만 staff/_retired/로 옮기고 업무 기록(녹화·매뉴얼·매크로)은 그대로 둔다.
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAFF_DIR = ROOT / "staff"
RETIRED_DIR = STAFF_DIR / "_retired"
MAX_HISTORY = 50
AVATARS = ["🧑‍💼", "👩‍💼", "🧑‍💻", "👩‍💻", "🤖", "🦉", "🐻", "🐱", "🦊", "🐧"]
STEP_TYPES = ("recv", "run", "calc", "ai", "approve", "output")
DUTY_STEP_LINE = re.compile(r"^\[단계 (\d+)/(\d+)\]\s*(.*)")

# 비밀 값(비밀번호 등)은 파일에 남기지 않고 결재 전까지 메모리에만 둔다
_secrets: dict[str, dict] = {}


class StaffError(ValueError):
    pass


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _path(sid: str) -> Path:
    if not re.fullmatch(r"s\d{8,}", sid or ""):
        raise StaffError("잘못된 직원 id입니다.")
    p = STAFF_DIR / f"{sid}.json"
    if not p.exists():
        raise StaffError("없는 직원입니다.")
    return p


def _migrate(s: dict) -> dict:
    """예전 직원(매크로 1개) → 업무 묶음 1개."""
    if "duties" not in s:
        mid, mname = s.pop("macro", None), s.pop("macro_name", None)
        s.pop("kind", None)
        s["duties"] = [] if not mid else [{
            "id": "d1", "name": mname or mid, "verified": s.pop("verified", False), "source": s.get("source", "record"),
            "steps": [{"id": "s1", "type": "run", "name": mname or mid, "macro": mid}]}]
        if s.get("task"):
            s["task"]["duty"] = "d1"
    return s


def load(sid: str) -> dict:
    return _migrate(json.loads(_path(sid).read_text(encoding="utf-8")))


def save(s: dict) -> dict:
    STAFF_DIR.mkdir(exist_ok=True)
    (STAFF_DIR / f"{s['id']}.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    return s


def all_staff() -> list[dict]:
    if not STAFF_DIR.exists():
        return []
    items = [_migrate(json.loads(p.read_text(encoding="utf-8"))) for p in STAFF_DIR.glob("s*.json")]
    return sorted(items, key=lambda s: s["hired"])


def duty_of(s: dict, did: str) -> dict:
    d = next((d for d in s["duties"] if d["id"] == did), None)
    if not d:
        raise StaffError("없는 업무 묶음입니다.")
    return d


def single_duty(macro: dict, name: str = "", source: str = "record") -> dict:
    """매크로 1개로 된 업무 묶음."""
    mname = macro.get("name") or macro["id"]
    return {"id": "d1", "name": name or mname, "verified": False, "source": source,
            "steps": [{"id": "s1", "type": "run", "name": mname, "macro": macro["id"]}]}


def check_duty(duty: dict, macro_exists) -> dict:
    """업무 묶음 모양 검사·정리. 문제가 있으면 StaffError."""
    name = str(duty.get("name") or "").strip()[:40]
    if not name:
        raise StaffError("업무 묶음 이름을 넣어 주세요.")
    steps = duty.get("steps") or []
    if not steps:
        raise StaffError("업무 묶음에 단계가 하나도 없습니다.")
    ids = set()
    clean = []
    for i, st in enumerate(steps, 1):
        if st.get("type") not in STEP_TYPES:
            raise StaffError(f"{i}번째 단계 종류를 모릅니다: {st.get('type')}")
        sid = str(st.get("id") or f"s{i}")
        if sid in ids:
            sid = f"s{i}_{len(ids)}"
        ids.add(sid)
        c = {"id": sid, "type": st["type"], "name": str(st.get("name") or f"{i}단계").strip()[:40]}
        if st["type"] == "run":
            if not st.get("macro") or not macro_exists(st["macro"]):
                raise StaffError(f"{i}번째 단계 '{c['name']}': 실행할 개별 업무(매크로)를 골라 주세요.")
            c["macro"] = st["macro"]
            if st.get("input_from"):
                c["input_from"] = st["input_from"]
        elif st["type"] == "recv":   # 📥 다른 직원 결과 받기
            if not re.fullmatch(r"s\d{8,}", str(st.get("staff") or "")) or not (STAFF_DIR / f"{st['staff']}.json").exists():
                raise StaffError(f"{i}번째 단계 '{c['name']}': 결과를 받을 직원을 골라 주세요.")
            c.update(staff=st["staff"], duty=str(st.get("duty") or ""), fresh="any" if st.get("fresh") == "any" else "today")
        elif st["type"] == "calc":
            c.update(input=st.get("input") or "", plan=st.get("plan") or [], **({"as": st["as"]} if st.get("as") else {}))
            if isinstance(st.get("ui"), dict):   # 조립 화면에서 고른 계산 방식·칸 (다시 고칠 때 그대로 보이게)
                c["ui"] = st["ui"]
            if not c["plan"]:
                raise StaffError(f"{i}번째 단계 '{c['name']}': 계산 방식을 정해 주세요.")
        elif st["type"] == "ai":
            if not str(st.get("instruction", "")).strip():
                raise StaffError(f"{i}번째 단계 '{c['name']}': AI에게 시킬 내용을 적어 주세요.")
            c.update(instruction=str(st["instruction"])[:2000], inputs=list(st.get("inputs") or []))
        elif st["type"] == "approve":
            c["message"] = str(st.get("message") or "여기까지 결과를 확인하고 계속할까요?")[:300]
        elif st["type"] == "output":
            c.update(kind=st.get("kind") if st.get("kind") in ("excel", "pdf", "both") else "excel",
                     include=list(st.get("include") or []))
        clean.append(c)
    for c in clean:   # 앞 단계만 참조할 수 있음
        before = [x["id"] for x in clean[: clean.index(c)]]
        for ref in [c.get("input_from"), c.get("input"), *c.get("inputs", []), *c.get("include", [])]:
            if ref and ref not in before:
                raise StaffError(f"'{c['name']}' 단계가 아직 없는(뒤에 있는) 단계 '{ref}'를 가리킵니다.")
    return {"id": duty.get("id") or "", "name": name, "verified": bool(duty.get("verified")),
            "source": duty.get("source") or "assemble", "steps": clean}


def hire(name: str, avatar: str, role: str, duty: dict, confirm_daily: bool, ask_each_time: bool) -> dict:
    name = (name or "").strip()[:20] or f"{duty['name']} 담당"
    sid = f"s{int(time.time() * 1000)}"
    duty["id"] = "d1"
    return save({
        "id": sid, "name": name, "avatar": avatar if avatar in AVATARS else AVATARS[len(all_staff()) % len(AVATARS)],
        "role": (role or "").strip()[:80], "hired": _now(),
        "confirm_daily": bool(confirm_daily), "ask_each_time": bool(ask_each_time),
        "status": "idle", "task": None, "history": [], "duties": [duty],
    })


def add_duty(sid: str, duty: dict) -> dict:
    s = load(sid)
    used = {d["id"] for d in s["duties"]}
    n = 1
    while f"d{n}" in used:
        n += 1
    duty["id"] = f"d{n}"
    s["duties"].append(duty)
    return save(s)


def update_duty(sid: str, did: str, duty: dict) -> dict:
    s = load(sid)
    old = duty_of(s, did)
    if s.get("task") and s["task"].get("duty") == did and s["status"] in ("pending", "working", "asking", "queued"):
        raise StaffError("이 업무 묶음으로 근무(또는 결재 대기) 중이라 지금은 고칠 수 없습니다.")
    changed = json.dumps(old["steps"], sort_keys=True) != json.dumps(duty["steps"], sort_keys=True)
    old.update(name=duty["name"], steps=duty["steps"])
    if changed:   # 단계가 바뀌면 다시 검증(첫 근무 결재)
        old["verified"] = False
    return save(s)


def remove_duty(sid: str, did: str) -> dict:
    s = load(sid)
    duty_of(s, did)
    if s.get("task") and s["task"].get("duty") == did:
        raise StaffError("이 업무 묶음으로 근무(또는 결재 대기) 중이라 뺄 수 없습니다.")
    s["duties"] = [d for d in s["duties"] if d["id"] != did]
    return save(s)


def fire(sid: str) -> dict:
    """해고: 직원 정보만 보관 폴더로 옮긴다 (업무 기록은 그대로)."""
    s = load(sid)
    if s["status"] in ("working", "asking"):
        raise StaffError("근무 중인 직원은 해고할 수 없습니다. 근무가 끝난 뒤 다시 시도하세요.")
    RETIRED_DIR.mkdir(parents=True, exist_ok=True)
    s["fired"] = _now()
    (RETIRED_DIR / f"{sid}.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    _path(sid).unlink()
    _secrets.pop(sid, None)
    return s


def update_settings(sid: str, body: dict) -> dict:
    s = load(sid)
    if "name" in body and str(body["name"]).strip():
        s["name"] = str(body["name"]).strip()[:20]
    if body.get("avatar") in AVATARS:
        s["avatar"] = body["avatar"]
    if "role" in body:
        s["role"] = str(body["role"]).strip()[:80]
    for k in ("confirm_daily", "ask_each_time"):
        if k in body:
            s[k] = bool(body[k])
    # 업무 묶음 이름만 바꾸기 (단계는 그대로라 검증·첫 근무 결재를 다시 받지 않음)
    for d in s["duties"]:
        nm = str((body.get("duty_names") or {}).get(d["id"]) or "").strip()[:40]
        if nm:
            d["name"] = nm
    return save(s)


# ------------------------------------------------------------------ 지시·결재·근무

def plan_of(duty: dict, shown_values: dict) -> dict:
    """결재용 업무 계획: 단계 목록과 값."""
    return {"steps": [{"name": st["name"], "type": st["type"]} for st in duty["steps"]],
            "total": len(duty["steps"]), "values": shown_values}


def assign(sid: str, did: str, values: dict, shown: dict, secrets: dict, note: str, by: str = "팀장") -> tuple[dict, bool]:
    """업무 지시. 결재가 필요하면 pending, 아니면 (직원, True) — 바로 시작하라는 뜻.
    values: {단계 id: {변수: 값}} (비밀 값 제외), secrets: 비밀 값 (메모리에만), shown: 결재 화면용 값."""
    s = load(sid)
    duty = duty_of(s, did)
    if s["status"] in ("working", "pending", "asking", "queued"):
        raise StaffError(f"{s['name']} 직원은 이미 {'근무 중' if s['status'] in ('working', 'asking') else '순서를 기다리는 중' if s['status'] == 'queued' else '결재 대기 중'}입니다.")
    _secrets[sid] = secrets
    s["task"] = {"duty": did, "duty_name": duty["name"], "note": (note or "").strip()[:100] or duty["name"],
                 "assigned": _now(), "values": values, "plan": plan_of(duty, shown), "by": by}
    need = not duty.get("verified") or s.get("confirm_daily", True)
    s["status"] = "pending" if need else "approved"
    save(s)
    return s, not need


def values_for_run(sid: str) -> dict:
    s = load(sid)
    vals = json.loads(json.dumps((s["task"] or {}).get("values", {})))
    for stid, kv in _secrets.get(sid, {}).items():
        vals.setdefault(stid, {}).update(kv)
    return vals


def mark_started(sid: str, job_id: str) -> dict:
    s = load(sid)
    s["status"] = "working"
    s["task"]["job"] = job_id
    s["task"]["started"] = _now()
    _secrets.pop(sid, None)
    return save(s)


def reject(sid: str, reason: str = "") -> dict:
    s = load(sid)
    if s["status"] != "pending":
        raise StaffError("결재 대기 중인 업무가 없습니다.")
    _add_history(s, "rejected", f"팀장 반려{': ' + reason if reason else ''}", {})
    s["status"], s["task"] = "idle", None
    _secrets.pop(sid, None)
    return save(s)


def _add_history(s: dict, result: str, summary: str, extra: dict) -> None:
    t = s.get("task") or {}
    if t.get("started"):   # 근무 시간 (시작 → 끝, 초) — 이력 통계용
        try:
            extra = {"duration": max(0, round((datetime.now() - datetime.fromisoformat(t["started"])).total_seconds())), **extra}
        except ValueError:
            pass
    s["history"] = ([{"at": _now(), "duty_id": t.get("duty", ""), "duty": t.get("duty_name", ""), "note": t.get("note", ""),
                      "values": t.get("plan", {}).get("values", {}), "result": result, "summary": summary, **extra}]
                    + s.get("history", []))[:MAX_HISTORY]


def sync(s: dict, jobs: dict) -> dict:
    """근무 중인 직원의 진행률·중간 결재를 작업 로그와 근무 폴더로 계산하고, 끝났으면 결과를 기록한다."""
    if s["status"] not in ("working", "asking"):
        return s
    t = s["task"] or {}
    job = jobs.get(t.get("job"))
    if job is None:   # 관리 서버가 다시 켜져 작업 정보를 잃은 경우
        _add_history(s, "failed", "관리 프로그램이 다시 시작되어 근무가 중단되었습니다. 다시 지시해 주세요.", {})
        s["status"], s["task"] = "failed", None
        return save(s)
    lines = [m for m in (DUTY_STEP_LINE.match(l) for l in job["log"]) if m]
    total = t.get("plan", {}).get("total") or 0
    cur = lines[-1] if lines else None
    s["progress"] = {"done": (int(cur.group(1)) - 1) if cur else 0, "total": total,
                     "current": cur.group(3) if cur else "", "last": job["log"][-1] if job["log"] else ""}
    ddir = job.get("duty_dir")
    ap = Path(ddir) / "approval.json" if ddir else None
    if job["status"] == "running":
        if ap and ap.exists():
            try:
                s["approval"] = json.loads(ap.read_text(encoding="utf-8"))
                s["status"] = "asking"
            except Exception:
                pass
        else:
            s.pop("approval", None)
            s["status"] = "working"
        return s
    s.pop("approval", None)
    r = job.get("result")
    if r:
        files = r.get("outputs") or [f for st in r.get("steps", []) for f in st.get("files", [])][-3:]
        _add_history(s, r["status"], r["message"], {"run": Path(r["run_dir"]).name, "files": files,
                                                     "steps": [{k: st.get(k) for k in ("name", "type", "status", "message", "files")}
                                                               for st in r.get("steps", [])],
                                                     "ai_texts": [{"name": st["name"], "text": st["text"]} for st in r.get("steps", []) if st.get("text")]})
        if r["status"] == "done":
            duty_of(s, t["duty"])["verified"] = True
        s["status"] = r["status"] if r["status"] in ("done", "partial", "stopped") else "failed"
    else:
        tail = " / ".join(job["log"][-2:]) if job["log"] else ""
        _add_history(s, "failed", f"실행하지 못했습니다. {tail}".strip(), {})
        s["status"] = "failed"
    s["task"] = None
    s.pop("progress", None)
    return save(s)


FINISHED = ("done", "partial", "stopped", "failed")


# ------------------------------------------------------------------ ⏰ 예약 근무 (3단계)
SCHEDULE_KINDS = {"daily": "매일", "weekdays": "평일(월~금)", "weekly": "매주", "monthly": "매달"}
WEEK = "월화수목금토일"


def check_schedule(sc: dict) -> dict:
    """예약 근무 설정 검사·정리."""
    if not sc or not sc.get("on"):
        return {"on": False}
    kind = sc.get("kind") if sc.get("kind") in SCHEDULE_KINDS else "daily"
    t = str(sc.get("time") or "09:00")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
        raise StaffError("근무 시각은 09:00 처럼 넣어 주세요.")
    out = {"on": True, "kind": kind, "time": t}
    if kind == "weekly":
        days = sorted({int(d) for d in (sc.get("days") or []) if str(d).isdigit() and 0 <= int(d) <= 6})
        if not days:
            raise StaffError("매주 근무할 요일을 하나 이상 골라 주세요.")
        out["days"] = days
    if kind == "monthly":
        d = int(sc.get("day") or 1)
        if not 1 <= d <= 31:
            raise StaffError("매달 근무할 날짜는 1~31 사이로 넣어 주세요.")
        out["day"] = d
    return out


def schedule_text(sc: dict) -> str:
    if not sc or not sc.get("on"):
        return ""
    k = sc["kind"]
    when = {"weekly": "매주 " + ",".join(WEEK[d] for d in sc.get("days", [])), "monthly": f"매달 {sc.get('day')}일"}.get(k, SCHEDULE_KINDS[k])
    return f"{when} {sc['time']}"


def is_due(sc: dict, now: datetime) -> bool:
    """오늘 근무하는 날이고, 시각이 지났고, 오늘 아직 안 했으면 True."""
    if not sc or not sc.get("on") or sc.get("last") == now.date().isoformat():
        return False
    if now.strftime("%H:%M") < sc["time"]:
        return False
    k, wd = sc["kind"], now.weekday()
    if k == "weekdays":
        return wd < 5
    if k == "weekly":
        return wd in sc.get("days", [])
    if k == "monthly":   # 31일처럼 없는 날은 그달 마지막 날에
        import calendar
        last = calendar.monthrange(now.year, now.month)[1]
        return now.day == min(sc.get("day", 1), last)
    return True


def set_schedule(sid: str, did: str, sc: dict) -> dict:
    s = load(sid)
    d = duty_of(s, did)
    sc = check_schedule(sc)
    if sc.get("on") and datetime.now().strftime("%H:%M") >= sc["time"]:
        sc["last"] = datetime.now().date().isoformat()   # 오늘 시각이 이미 지났으면 다음 근무일부터
    d["schedule"] = sc
    return save(s)


def mark_schedule_done(sid: str, did: str) -> None:
    s = load(sid)
    sc = duty_of(s, did).get("schedule") or {}
    if sc.get("on"):
        sc["last"] = datetime.now().date().isoformat()
        save(s)


# ------------------------------------------------------------------ 🔗 앞 직원이 끝나면 이어서 근무
def set_after(sid: str, did: str, af: dict) -> dict:
    """업무 묶음의 시작 조건: 고른 직원들이 모두 근무를 마치면(완료) 이어서 근무. 켠 뒤에 끝난 근무부터 센다."""
    s = load(sid)
    d = duty_of(s, did)
    if not af or not af.get("on"):
        d["after"] = {"on": False}
        return save(s)
    ids = [x for x in dict.fromkeys(str(x) for x in af.get("staff") or []) if x != sid]
    for x in ids:
        _path(x)   # 없는 직원이면 StaffError
    if not ids:
        raise StaffError("먼저 근무를 마쳐야 할 직원을 하나 이상 골라 주세요.")
    d["after"] = {"on": True, "staff": ids, "since": _now()}
    return save(s)


def after_due(d: dict, others: dict[str, dict]) -> bool:
    """고른 직원들이 모두, 이 묶음이 마지막으로 이어서 시작한 뒤(또는 켠 뒤)에 근무를 완료했으면 True."""
    af = d.get("after") or {}
    if not af.get("on") or not af.get("staff"):
        return False
    mark = max(af.get("since", ""), af.get("last", ""))
    for x in af["staff"]:
        o = others.get(x)
        if not o or o.get("status") in ("working", "asking", "queued", "approved", "pending"):
            return False
        last_done = next((h["at"] for h in o.get("history", []) if h.get("result") == "done"), "")
        if last_done <= mark:
            return False
    return True


def mark_after_done(sid: str, did: str) -> None:
    s = load(sid)
    af = duty_of(s, did).get("after") or {}
    if af.get("on"):
        af["last"] = _now()
        save(s)


# ------------------------------------------------------------------ 🚦 동시 근무 줄 세우기 (3단계)
def mark_queued(sid: str, why: str) -> dict:
    s = load(sid)
    s["status"] = "queued"
    s["task"]["queued_at"] = _now()
    s["task"]["queue_reason"] = why
    return save(s)


def _rate(items: list[dict]) -> dict:
    runs = [h for h in items if h.get("result") in FINISHED]
    durs = [h["duration"] for h in runs if isinstance(h.get("duration"), (int, float))]
    ok = sum(1 for h in runs if h["result"] == "done")
    return {"runs": len(runs), "done": ok,
            "partial": sum(1 for h in runs if h["result"] == "partial"),
            "problem": sum(1 for h in runs if h["result"] in ("stopped", "failed")),
            "rejected": sum(1 for h in items if h.get("result") == "rejected"),
            "rate": round(ok / len(runs) * 100) if runs else None,
            "avg_sec": round(sum(durs) / len(durs)) if durs else None,
            "last": items[0]["at"] if items else None}


def stats(s: dict) -> dict:
    """업무 이력 통계: 전체·업무 묶음별 성공률·평균 근무 시간·반려 수, 최근 결과 흐름, 결과 파일 모아 보기."""
    hist = s.get("history", [])
    by_duty = []
    for d in s["duties"]:
        mine = [h for h in hist if h.get("duty_id") == d["id"] or (not h.get("duty_id") and h.get("duty") == d["name"])]
        by_duty.append({"id": d["id"], "name": d["name"], "verified": d.get("verified", False), **_rate(mine)})
    files = []
    for h in hist:
        for f in h.get("files") or []:
            files.append({"path": f, "at": h["at"], "duty": h.get("duty", ""), "note": h.get("note", ""), "result": h["result"]})
        for f in h.get("downloads") or []:   # 예전 형식
            files.append({"path": f"{h.get('run', '')}/{f}", "at": h["at"], "duty": h.get("duty", ""), "note": h.get("note", ""), "result": h["result"]})
    return {"all": _rate(hist), "duties": by_duty,
            "trend": [h["result"] for h in hist if h.get("result") in FINISHED][:12][::-1],
            "files": files[:100]}


def acknowledge(sid: str) -> dict:
    """완료·멈춤·실패 보고를 확인하면 대기로."""
    s = load(sid)
    if s["status"] in ("done", "partial", "stopped", "failed"):
        s["status"] = "idle"
        save(s)
    return s
