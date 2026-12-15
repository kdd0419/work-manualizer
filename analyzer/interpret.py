"""1단계 - 녹화 이벤트를 사람이 읽는 업무 단계로 해석한다.

실행: python -m analyzer.interpret recordings/<id> [--no-ai] [--prompt-version v1]
결과: recordings/<id>/steps.json

역할 분담:
- 코드가 정하는 것: 동작 종류(이동/입력/선택/클릭/다운로드/제출), 입력값, 요소 위치 정보
- AI가 정하는 것: 화면에 보이는 대상 이름, 단계 설명, 의미 없는 클릭 제외, 데이터 변경 여부
"""
import argparse
import re
from pathlib import Path
from urllib.parse import urlparse

from .common import (fill_prompt, load_prompt, now_iso, read_json, resolve_recording,
                     write_json)
from .josa import fix_josa

BATCH_SIZE = 8   # 한 번의 AI 요청에 묶는 이벤트 수 (무료 등급 요청 수 절약)
CHANGE_WORDS = ("저장", "등록", "수정", "삭제", "승인", "신청", "확정", "제출", "출석", "작성", "전송")
LOCATOR_KEYS = ("tag", "id", "name", "input_type", "label", "group_label", "text", "selector", "frame", "frame_url")
TAG_KO = {"div": "영역", "span": "글자", "li": "목록 항목", "td": "표 칸", "th": "표 머리", "tr": "표 줄", "img": "그림",
          "p": "글", "i": "아이콘", "svg": "아이콘", "ul": "목록", "table": "표", "section": "영역", "label": "항목"}


def _path(url: str) -> str:
    """URL을 경로+쿼리로 줄인다 (AI에 보내는 용도)."""
    u = urlparse(url)
    return u.path + (f"?{u.query}" if u.query else "")


def prefilter(events: list[dict]) -> list[dict]:
    """AI에 보내기 전에 코드로 확실히 정리할 수 있는 것을 정리하고 동작 종류를 붙인다.

    - 첫 페이지 이동만 '이동' 단계로 남긴다 (나머지 이동은 클릭의 결과)
    - 버튼 클릭으로 일어난 submit은 제외
    - 다운로드는 바로 앞 클릭에 붙여 '다운로드' 단계로 만든다
    - 같은 입력칸을 다른 동작 없이 다시 입력했으면 앞의 입력은 제외
    """
    out: list[dict] = []
    first_nav = True
    for ev in events:
        kind = ev["type"]
        c = dict(ev)
        if kind == "navigate":
            if not first_nav:
                continue
            first_nav = False
            c["action"], c["value"] = "이동", ev["url"]
        elif kind == "submit":
            if ev.get("via") == "click":
                continue
            c["action"] = "제출"
        elif kind == "download":
            click = next((x for x in reversed(out) if x["action"] == "클릭"), None)
            if click is not None:
                click["action"] = "다운로드"
                click["download_filename"] = ev.get("filename", "")
            continue
        elif kind == "enter":   # 입력칸에서 Enter (검색창 등)
            c["action"] = "엔터"
            c.pop("value", None)
        elif kind == "input":
            c["action"] = "입력"
        elif kind == "change":
            c["action"] = "선택"
            c["option_value"] = ev.get("value", "")
            c["value"] = ev.get("option_text") or ev.get("value", "")
        elif kind == "click":
            if ev.get("input_type") == "radio":
                c["action"] = "선택"
            else:
                c["action"] = "클릭"
                c.pop("value", None)
                # 누를 수 없는 곳(빈 영역·긴 글 상자)을 누른 것: 버튼·메뉴가 아니고 짧은 이름도 없으면 업무 단계가 아님
                # (짧은 글자가 있는 칸은 표의 줄 선택처럼 쓰일 수 있어 남긴다)
                if ev.get("clickable") is False and not (ev.get("text") or ev.get("label")):
                    c["auto_drop"] = "누를 수 있는 버튼·메뉴가 아닌 빈 곳을 누름"
        else:
            continue
        # 같은 칸 반복 입력: 직전 단계가 같은 칸 입력이면 앞의 것을 버린다
        if c["action"] in ("입력", "선택") and out and out[-1]["action"] == c["action"] \
                and out[-1].get("selector") == c.get("selector"):
            out.pop()
        out.append(c)
    return out


def _ai_view(c: dict) -> dict:
    """AI에 보낼 이벤트 요약 (불필요한 필드 제거)."""
    keys = ("seq", "action", "tag", "id", "name", "input_type", "label", "group_label",
            "short_text", "text", "value", "download_filename")
    v = {k: c[k] for k in keys if c.get(k) not in (None, "")}
    v["page"] = _path(c.get("url", ""))
    v["page_title"] = c.get("title", "")
    return v


def _hint(ph: str) -> str:
    """입력칸 안내 글자에서 핵심 말만: '검색어를 입력해 주세요.' → '검색어', '종목명·지수명 입력' → '종목명·지수명'."""
    s = re.sub(r"\s*(을|를)?\s*(입력|검색|선택)\s*(해\s*)?(주세요|하세요|하십시오|바랍니다)?[.!…\s]*$", "", (ph or "").strip())
    return s.strip(" .") or (ph or "").strip()


def default_target(c: dict) -> str:
    """규칙 기반 대상 이름."""
    if c["action"] == "이동":
        return c.get("title") or "시작 화면"
    if c.get("input_type") == "radio":
        return c.get("group_label") or c.get("name") or "선택 항목"
    name = c.get("label") or c.get("short_text") or c.get("text") or _hint(c.get("placeholder", "")) or c.get("name") or ""
    if not name:   # 이름 없는 요소: 'div' 같은 태그 이름 대신 알아보기 쉬운 말로
        name = f"이름 없는 {TAG_KO.get(c.get('tag', ''), c.get('tag') or '항목')}"
    if len(name) > 24:
        name = name[:24].rstrip() + "…"   # 긴 문장은 줄여서 표시
    if c["action"] in ("클릭", "다운로드") and c.get("tag") in ("button", "input"):
        return f"{name} 버튼"
    return name


def default_description(c: dict, target: str) -> str:
    """규칙 기반 단계 설명."""
    a = c["action"]
    if a == "이동":
        return f"{target} 화면을 연다"
    if a == "입력":
        return f"{target}을(를) 입력한다"
    if a == "선택":
        return f"{target}을(를) 선택한다"
    if a == "다운로드":
        return f"{target}을(를) 눌러 파일({c.get('download_filename', '')})을 내려받는다"
    if a == "제출":
        return "입력한 내용을 제출한다"
    if a == "엔터":
        return f"{target}에서 Enter 키를 눌러 실행한다"
    if target.startswith("이름 없는 "):
        return f"화면 사진의 빨간 상자 부분({target})을 클릭한다"
    return f"{target}을(를) 클릭한다"


def _with_screen(desc: str, c: dict, prev_title: str | None) -> str:
    """화면(페이지 제목)이 바뀐 첫 단계에는 어느 화면인지 붙인다 (AI 없이도 맥락이 보이게)."""
    title = (c.get("title") or "").strip()
    if c["action"] == "이동" or not title or title == prev_title:
        return desc
    return f"'{title[:30]}' 화면에서 {desc}"


def _fill_missing_shots(steps: list[dict], events: list[dict]) -> None:
    """사진이 없는 단계: 같은 화면의 바로 다음(없으면 앞) 기록 사진을 쓴다 — 빨리 넘어가 못 찍은 화면 보완."""
    by_seq = {e["seq"]: e for e in events}
    for i, s in enumerate(steps):
        if s.get("screenshot"):
            continue
        ev = by_seq.get(s["event_seq"], {})
        later = [e for e in events if e["seq"] > s["event_seq"] and e.get("screenshot")
                 and (e.get("url") == ev.get("url") or e["type"] == "navigate")]
        pick = later[0]["screenshot"] if later else next((p["screenshot"] for p in reversed(steps[:i]) if p.get("screenshot")), "")
        if pick:
            s["screenshot"] = pick
            s["note"] = (s.get("note", "") + " 사진은 가까운 화면으로 대신함").strip()


def _guess_changes(c: dict) -> bool:
    """버튼 문구로 데이터 변경 단계인지 추정한다 (AI 판단과 합쳐서 사용).

    메뉴 링크(a)는 '점검 결과 등록'처럼 글자가 겹쳐도 화면 이동일 뿐이므로 제외한다.
    """
    if c["action"] == "제출":
        return c.get("form_method") == "post" and "login" not in c.get("url", "")
    if c["action"] != "클릭" or c.get("tag") not in ("button", "input"):
        return False
    # POST 폼의 제출 버튼은 서버 데이터를 바꾸는 동작으로 본다 (로그인 제외)
    if c.get("form_method") == "post" and "login" not in c.get("url", ""):
        return True
    words = f"{c.get('text', '')} {c.get('label', '')} {c.get('id', '')}"
    return any(w in words for w in CHANGE_WORDS)


def _ask_ai(name: str, batch: list[dict], previous: list[str], rec_dir: Path,
            prompt_version: str) -> dict:
    """이벤트 묶음 하나를 AI에 보내 해석 결과를 받는다."""
    from .llm_client import generate_json

    prompt = fill_prompt(load_prompt("interpret", prompt_version),
                         RECORDING_NAME=name,
                         PREVIOUS="\n".join(previous[-5:]) or "(없음)",
                         EVENTS=[_ai_view(c) for c in batch])
    images = [(f"[이벤트 {c['seq']} 스크린샷]", rec_dir / c["screenshot"])
              for c in batch if c.get("screenshot") and (rec_dir / c["screenshot"]).exists()]
    return generate_json(prompt, images)


def interpret(rec: str | Path, use_ai: bool = True, prompt_version: str = "v1",
              log=print) -> Path:
    """녹화를 해석해 steps.json을 만들고 경로를 돌려준다."""
    rec_dir = resolve_recording(rec)
    data = read_json(rec_dir / "events.json")
    if data.get("kind") == "excel":   # 엑셀 녹화는 전용 해석기로
        from .excel_interpret import interpret_excel
        path = interpret_excel(rec_dir, data, use_ai, prompt_version, log)
        _overview(rec_dir, use_ai, log)
        return path
    if data.get("kind") == "window":  # 창 녹화(PC 프로그램)도 전용 해석기로
        from .window_interpret import interpret_window
        path = interpret_window(rec_dir, data, use_ai, prompt_version, log)
        _overview(rec_dir, use_ai, log)
        return path
    cands = prefilter(data["events"])
    auto = [c for c in cands if c.get("auto_drop")]
    cands = [c for c in cands if not c.get("auto_drop")]
    log(f"이벤트 {len(data['events'])}개 → 해석 대상 {len(cands)}개"
        + (f" (빈 곳 클릭 {len(auto)}개는 자동으로 뺌)" if auto else ""))

    ai_steps: dict[int, dict] = {}
    dropped: list[dict] = []
    if use_ai:
        previous: list[str] = []
        for i in range(0, len(cands), BATCH_SIZE):
            batch = cands[i:i + BATCH_SIZE]
            log(f"AI 해석 요청 {i // BATCH_SIZE + 1}/{(len(cands) - 1) // BATCH_SIZE + 1} "
                f"(이벤트 {batch[0]['seq']}~{batch[-1]['seq']})")
            res = _ask_ai(data.get("name", ""), batch, previous, rec_dir, prompt_version)
            seqs = {c["seq"] for c in batch}
            for s in res.get("steps", []):
                if isinstance(s, dict) and s.get("event_seq") in seqs:
                    ai_steps[s["event_seq"]] = s
                    previous.append(f"- {s.get('description', '')}")
            for d in res.get("dropped", []):
                if isinstance(d, dict) and d.get("event_seq") in seqs:
                    dropped.append(d)

    dropped_seqs = {d["event_seq"] for d in dropped}
    steps: list[dict] = []
    prev_title = None
    for c in cands:
        # AI는 '클릭'만 제외할 수 있다. 입력·선택·다운로드 등은 재실행에 꼭 필요하므로 남긴다.
        if c["seq"] in dropped_seqs and c["action"] == "클릭":
            continue
        ai = ai_steps.get(c["seq"], {})
        target = str(ai.get("target") or default_target(c))
        step = {
            "step": len(steps) + 1,
            "event_seq": c["seq"],
            "action": c["action"],
            "target": target,
            "value": c.get("value", "") if c["action"] not in ("클릭", "다운로드", "제출", "엔터") else "",
            "description": fix_josa(str(ai.get("description") or _with_screen(default_description(c, target), c, prev_title))),
            "changes_data": bool(ai.get("changes_data")) or _guess_changes(c),
            "locator": {k: c.get(k, "") for k in LOCATOR_KEYS},
            "page_url": c.get("url", ""),
            "screenshot": c.get("screenshot", ""),
        }
        if c.get("option_value"):
            step["option_value"] = c["option_value"]
        if c.get("download_filename"):
            step["download_filename"] = c["download_filename"]
        if c.get("click_at") and c["action"] in ("클릭", "다운로드"):
            step["click_at"] = c["click_at"]   # 요소 안에서 누른 자리 (실행 때 같은 자리를 누름)
        if c["action"] == "클릭" and c.get("input_type") == "checkbox" and isinstance(c.get("checked"), bool):
            step["checked"] = c["checked"]     # 누른 뒤 상태 — 실행 때 이미 그 상태면 누르지 않음
        if use_ai and c["seq"] not in ai_steps and c["seq"] not in dropped_seqs:
            step["note"] = "AI 응답에 없어 규칙 기반으로 채움"
        prev_title = (c.get("title") or "").strip() or prev_title
        steps.append(step)
    _fill_missing_shots(steps, data["events"])
    dropped += [{"event_seq": c["seq"], "reason": c["auto_drop"]} for c in auto]

    from .llm_client import model_name
    out = {
        "recording_id": data["id"],
        "recording_name": data.get("name", ""),
        "start_url": data.get("start_url", ""),
        "generated_at": now_iso(),
        "model": model_name() if use_ai else "규칙 기반(AI 미사용)",
        "prompt_version": prompt_version if use_ai else None,
        "steps": steps,
        "dropped": [d for d in dropped if d["event_seq"] in {c["seq"] for c in cands + auto if c["action"] == "클릭"}],
    }
    path = write_json(rec_dir / "steps.json", out)
    log(f"단계 {len(steps)}개 → {path}")
    _overview(rec_dir, use_ai, log)
    return path


def _overview(rec_dir: Path, use_ai: bool, log) -> None:
    """단계 해석 뒤 업무·화면 개요도 함께 만든다 (실패해도 해석 결과는 그대로)."""
    from .overview import make_overview
    try:
        make_overview(rec_dir, use_ai=use_ai, log=log)
    except Exception as e:
        log(f"업무 개요를 만들지 못했습니다: {str(e).splitlines()[0][:150]}")


def main() -> None:
    """명령줄 실행."""
    parser = argparse.ArgumentParser(description="녹화 → 업무 단계 해석")
    parser.add_argument("recording", help="녹화 폴더 (recordings/<id>)")
    parser.add_argument("--no-ai", action="store_true", help="AI 없이 규칙 기반으로만 해석 (테스트용)")
    parser.add_argument("--prompt-version", default="v1")
    args = parser.parse_args()
    interpret(args.recording, use_ai=not args.no_ai, prompt_version=args.prompt_version)


if __name__ == "__main__":
    main()
