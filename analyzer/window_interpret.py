"""창 녹화(events.json, kind=window)를 업무 단계(steps.json)로 해석한다 — 매뉴얼용.

analyzer.interpret가 녹화 종류를 보고 이 모듈을 부른다.

역할 분담: 동작 종류·대상 이름·값은 코드가 녹화 기록에서 정한다 (접근성 정보로 읽은 버튼·메뉴 이름).
AI는 단계 설명 문장만 다듬고, 이름을 읽지 못한 곳(그림으로만 된 버튼 등)은 화면 사진을 보고 대상 이름을 채운다.
창 녹화는 화면 위치 기준이라 다시 실행하는 매크로는 만들지 않는다.
"""
from pathlib import Path

from .common import fill_prompt, load_prompt, now_iso, write_json
from .josa import fix_josa

ACTION = {"start": "창 열기", "click": "클릭", "double_click": "더블클릭", "right_click": "오른쪽 클릭",
          "drag": "끌기", "input": "입력", "key": "키 누르기"}
MAX_AI_IMAGES = 8   # AI에 보낼 화면 사진 수 (이름 없는 곳 위주)


def _target(el: dict) -> str:
    name, kind = el.get("name", ""), el.get("type_ko", "항목")
    return f"{name} {kind}" if name else f"(이름 없는 {kind})"


def _where(ev: dict) -> str:
    return f"'{ev.get('window_title', '')}' 창에서 " if ev.get("dialog") and ev.get("window_title") else ""


def describe(ev: dict) -> str:
    """규칙 기반 단계 설명."""
    t, el = ev["type"], ev.get("element") or {}
    name, kind = el.get("name", ""), el.get("type_ko", "항목")
    where = _where(ev)
    if t == "start":
        return f"'{ev.get('window_title', '')}' 창을 연다" + (f" ({ev['app']})" if ev.get("app") else "")
    if t == "key":
        return f"{where}{ev.get('key', '')} 키를 누른다"
    if t == "input":
        field = f"'{name}' 칸" if name else "입력 칸"
        if ev.get("password"):
            return f"{where}{field}에 비밀번호를 입력한다"
        return f"{where}{field}에 '{ev['value']}'을(를) 입력한다" if ev.get("value") else f"{where}{field}에 값을 입력한다"
    if name:
        path = " > ".join([*ev.get("path", [])[-1:], name]) if el.get("type") == "MenuItemControl" and ev.get("path") else name
        obj = f"'{path}' {kind}"
    else:
        obj = f"화면 사진에 빨간 원으로 표시한 곳({kind})"
    verb = {"double_click": "을(를) 두 번 누른다", "right_click": "에서 마우스 오른쪽 단추를 누른다",
            "drag": "을(를) 끌어서 옮긴다"}.get(t, "을(를) 누른다")
    return f"{where}{obj}{verb}"


def _guess_changes(ev: dict) -> bool:
    """버튼 이름으로 데이터 변경 단계(저장·등록·예매 등)인지 추정한다. 실행 때 허용하지 않으면 그 직전에 멈춘다."""
    from .interpret import CHANGE_WORDS
    el = ev.get("element") or {}
    if ev["type"] not in ("click", "double_click") or el.get("type") not in ("ButtonControl", "SplitButtonControl", "MenuItemControl"):
        return False
    return any(w in el.get("name", "") for w in CHANGE_WORDS + ("예매", "결제", "주문", "이체", "송금", "발송"))


def _step(ev: dict, data: dict) -> dict:
    el = ev.get("element") or {}
    t = ev["type"]
    target = ev.get("window_title", "") if t == "start" else (f"{ev.get('key', '')} 키" if t == "key" else _target(el))
    return {"event_seq": ev["seq"], "action": ACTION.get(t, t), "target": target,
            "value": ev.get("value", "") if t == "input" else "",
            "description": fix_josa(describe(ev)), "changes_data": _guess_changes(ev), "locator": {}, "page_url": "",
            "screenshot": ev.get("screenshot", ""),
            "window": {"title": ev.get("window_title") or data.get("window_title", ""), "app": data.get("app", ""),
                       "control_type": el.get("type", ""), "dialog": bool(ev.get("dialog")),
                       "named": bool(el.get("name")) or t in ("start", "key"),
                       "point": {"x": ev["x"], "y": ev["y"]} if "x" in ev else None,
                       **({"to": ev["to"]} if ev.get("to") else {}),   # 끌기: 놓은 위치 (창 안 좌표)
                       # 매크로로 다시 실행할 때 대상을 찾는 정보 (접근성 이름·자동화 id·종류)
                       "element": {k: el.get(k, "") for k in ("name", "type", "automation_id", "class")} if el else {},
                       "path": ev.get("path", []), "password": bool(ev.get("password")), "key": ev.get("key", ""),
                       # 체크박스: 누른 뒤 상태(체크됨/해제) — 실행 때 이미 그 상태면 누르지 않음
                       **({"checked": bool(ev["checked"])} if ev.get("checked") is not None else {}),
                       "kind": t}}


def _ai_polish(name: str, data: dict, steps: list[dict], rec_dir: Path, prompt_version: str, log) -> dict[int, dict]:
    """AI로 설명 문장을 다듬고, 이름을 못 읽은 곳은 화면 사진을 보고 대상을 채운다. 실패하면 {}."""
    from .llm_client import generate_json
    view = [{"step": s["step"], "action": s["action"], "target": s["target"], "value": s["value"],
             "window": s["window"]["title"], "description": s["description"],
             "name_unknown": not s["window"]["named"]} for s in steps]
    # 사진은 이름을 못 읽은 단계를 먼저, 남으면 앞에서부터
    order = [s for s in steps if not s["window"]["named"]] + [s for s in steps if s["window"]["named"]]
    images = []
    for s in order:
        if len(images) >= MAX_AI_IMAGES:
            break
        if s["screenshot"] and (rec_dir / s["screenshot"]).exists():
            images.append((f"[{s['step']}단계 화면 — 빨간 원이 누른 곳]", rec_dir / s["screenshot"]))
    try:
        res = generate_json(fill_prompt(load_prompt("window_interpret", prompt_version), RECORDING_NAME=name,
                                        APP=data.get("app", ""), STEPS=view), images)
    except Exception as e:
        log(f"AI 설명 다듬기 실패 → 규칙 기반 설명 사용 ({str(e).splitlines()[0][:150]})")
        return {}
    out = {}
    for s in (res.get("steps", []) if isinstance(res, dict) else []):
        if isinstance(s, dict) and isinstance(s.get("step"), int) and str(s.get("description", "")).strip():
            out[s["step"]] = {"description": str(s["description"]).strip(), "target": str(s.get("target", "")).strip()}
    return out


def interpret_window(rec_dir: Path, data: dict, use_ai: bool, prompt_version: str, log) -> Path:
    """창 녹화 → steps.json"""
    evs = data["events"]
    steps = []
    for i, ev in enumerate(evs):
        nxt = evs[i + 1] if i + 1 < len(evs) else None
        # '입력 칸 클릭' 바로 뒤에 같은 칸 '입력'이 오면 한 단계로 (사진은 칸을 누른 사진을 씀)
        if ev["type"] == "click" and nxt and nxt["type"] == "input" and nxt.get("element") == ev.get("element"):
            nxt.setdefault("screenshot", ev.get("screenshot", ""))
            if not nxt.get("screenshot"):
                nxt["screenshot"] = ev.get("screenshot", "")
            continue
        steps.append(_step(ev, data))
    for i, s in enumerate(steps, 1):
        s["step"] = i
    log(f"녹화 기록 {len(data['events'])}개 → 단계 {len(steps)}개")
    model = "규칙 기반(AI 미사용)"
    if use_ai and steps:
        log("AI 단계 설명 요청 (화면 사진 포함)")
        polished = _ai_polish(data.get("name", ""), data, steps, rec_dir, prompt_version, log)
        for s in steps:
            p = polished.get(s["step"])
            if not p:
                s["note"] = "AI 응답에 없어 규칙 기반으로 채움"
                continue
            if s["action"] == "입력" and "입력" not in p["description"]:   # AI가 동작을 바꿔 쓰면 규칙 기반 설명 유지
                s["note"] = "AI 설명이 동작과 달라 규칙 기반으로 채움"
                continue
            s["description"] = fix_josa(p["description"])
            if p["target"] and not s["window"]["named"]:   # 이름을 읽은 대상은 코드 값을 그대로 둔다
                s["target"] = p["target"]
                s["note"] = "대상 이름은 AI가 화면 사진을 보고 붙임"
        if polished:
            from .llm_client import model_name
            model = model_name()
    out = {
        "recording_id": data["id"],
        "recording_name": data.get("name", ""),
        "kind": "window",
        "app": data.get("app", ""),
        "window_title": data.get("window_title", ""),
        "source_file": data.get("source_file", ""),
        "start_url": "",
        "generated_at": now_iso(),
        "model": model,
        "prompt_version": prompt_version if use_ai else None,
        "steps": steps,
        "dropped": [],
    }
    path = write_json(rec_dir / "steps.json", out)
    for s in steps:
        log(f"  {s['step']:>2}. [{s['action']}] {s['description']}")
    log(f"단계 {len(steps)}개 → {path}")
    return path
