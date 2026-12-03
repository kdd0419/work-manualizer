"""말로 설명해 직원 고용 (1-B ③): 업무 설명 → AI 되묻기 → 계획 결재 → (첫 근무는 runner.agent) → 매크로·매뉴얼 저장.

clarify(goal, url)          애매한 부분만 되묻기 (질문 0~4개, 선택지·기본값)
make_plan(goal, url, answers)  답을 합쳐 AI가 그대로 수행할 지시문 + 결재용 순서
manual_md(name, plan, out)  첫 근무 기록으로 사람이 읽는 매뉴얼 만들기
"""
from .common import fill_prompt, load_prompt
from .josa import fix_josa
from .llm_client import INTERACTIVE_TIMEOUT, generate_json, last_model


def _s(v, n=400) -> str:
    return fix_josa(str(v or "").strip())[:n]


def clarify(goal: str, url: str) -> dict:
    res = generate_json(fill_prompt(load_prompt("talk_clarify"), GOAL=goal, URL=url), timeout=INTERACTIVE_TIMEOUT + 20)
    res = res if isinstance(res, dict) else {}
    qs = []
    for i, q in enumerate(res.get("questions") or []):
        if isinstance(q, dict) and str(q.get("question", "")).strip():
            choices = [_s(c, 80) for c in (q.get("choices") or []) if str(c).strip()][:4]
            qs.append({"id": f"q{i + 1}", "question": _s(q["question"], 200), "choices": choices,
                       "default": _s(q.get("default"), 80) or (choices[0] if choices else "")})
    return {"understood": _s(res.get("understood")), "questions": qs[:4],
            "draft_steps": [_s(x, 150) for x in (res.get("draft_steps") or [])][:10],
            "result": _s(res.get("result"), 200), "model": last_model()}


def make_plan(goal: str, url: str, answers: list[dict]) -> dict:
    ans = "\n".join(f"- {a.get('question')}: {a.get('answer')}" for a in answers if str(a.get("answer", "")).strip()) or "(없음)"
    res = generate_json(fill_prompt(load_prompt("talk_plan"), GOAL=goal, URL=url, ANSWERS=ans), timeout=INTERACTIVE_TIMEOUT + 20)
    res = res if isinstance(res, dict) else {}
    final_goal = _s(res.get("goal"), 1500) or goal
    return {"title": _s(res.get("title"), 30) or "새 업무", "goal": final_goal,
            "steps": [_s(x, 200) for x in (res.get("steps") or [])][:12],
            "result": _s(res.get("result"), 200), "caution": _s(res.get("caution"), 200), "model": last_model()}


def manual_md(name: str, plan: dict, out: dict) -> str:
    """첫 근무에서 실제로 한 단계로 매뉴얼을 만든다 (AI가 쓴 단계 설명 + 수집 열 + 계산 방법)."""
    lines = [f"# {name}", "", "> AI 직원이 말로 받은 업무를 직접 해 보고 만든 매뉴얼입니다. 사람이 같은 일을 할 때도 이 순서를 따르면 됩니다.", "",
             "## 업무 개요", "", f"- **하는 일**: {plan.get('goal', '')}", f"- **시작 사이트**: {out.get('start_url', '')}"]
    if plan.get("result"):
        lines.append(f"- **결과물**: {plan['result']}")
    lines += ["", "## 처리 순서", ""]
    for s in out.get("steps", []):
        lines.append(f"{s['step']}. **{fix_josa(s.get('description') or s['action'])}** ({s['action']})")
        if s["action"] == "수집":
            cols = [c for c in s["collect"]["columns"] if c]
            lines.append(f"    - 모으는 열: {', '.join(cols)}")
        if s["action"] == "계산":
            for d in s["calc"].get("describe", []):
                lines.append(f"    - {d}")
        if s["action"] in ("입력", "선택") and s.get("value"):
            lines.append(f"    - 값: `{s['value']}`")
    lines += ["", "## 주의사항", "",
              "- 금융 거래(매수·매도·주문·결제·이체 등)와 탈퇴는 AI 직원이 할 수 없도록 막혀 있습니다.",
              "- 사이트 화면이 바뀌어 목록이나 버튼을 찾지 못하면 그 단계에서 멈추고 보고합니다.",
              "- 계산은 AI가 아니라 정해진 계산 도구가 화면에서 읽은 값으로 합니다."]
    if plan.get("caution"):
        lines.append(f"- {plan['caution']}")
    return "\n".join(lines) + "\n"
