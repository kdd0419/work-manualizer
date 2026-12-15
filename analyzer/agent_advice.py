"""AI 직원이 업무를 끝내지 못했을 때: 원인 + 해낸 것 + 대체 방안 + 고친 업무 설명.

규칙 기반으로 먼저 만들고, AI가 연결돼 있으면 AI 설명으로 보강한다 (AI 답은 검증해서 빠진 곳은 규칙 값으로 채움).
명령줄 시험: python -m analyzer.agent_advice runs/agent_.../agent_result.json [--no-ai]
"""
import argparse
import json
import re
import sys
from pathlib import Path

FREE, MORE = "추가 비용 없음", "AI 호출이 늘어남"
SKIP_AI = {"needs_login", "busy", "rejected"}   # 할 일이 뻔해서 AI에게 묻지 않는 경우
MAX_ATTEMPTS = 3   # 같은 업무를 이만큼 시도해도 못 끝내면 자동 대안을 멈춘다 (AI 비용이 계속 나가지 않게)
# AI 서비스 자체의 문제 (다시 실행해도 같은 오류 — 대안 분석에 AI를 부르지 않음)
AI_ERR = re.compile(r"API 오류 (401|402|403|429)|credits|quota|RESOURCE_EXHAUSTED|billing|좋은 AI 모델이 설정", re.I)


def _ai_error(out: dict) -> str:
    """멈춘 이유가 AI 서비스(크레딧·한도·키) 문제면 그 오류 문장."""
    d = out.get("detail") or {}
    text = " ".join(str(x) for x in (out.get("message"), d.get("error")) if x)
    return text if AI_ERR.search(text) else ""


def _progress(out: dict) -> list[str]:
    """이번 근무에서 해낸 것 (모은 표·만든 파일)."""
    got = [f"표 '{k}' {len(v)}행" for k, v in (out.get("tables") or {}).items() if v]
    files = [Path(f).name for f in out.get("outputs") or []]
    return got + ([f"파일 {', '.join(files)}"] if files else [])


def rule_advice(out: dict) -> dict:
    """AI 없이 멈춘 이유별로 정한 대체 방안."""
    d = out.get("detail") or {}
    code = d.get("code") or out.get("status")
    opts: list[dict] = []
    cause = d.get("hint") or out.get("message") or ""
    if code == "step_limit":
        cause = f"판단 {d.get('turns') or ''}번을 다 쓸 때까지 끝내지 못했습니다. 목표에 할 일이 많거나 중간에 헤맸습니다."
        opts += [{"title": "업무를 나누기", "how": "업무 묶음으로 단계를 나눠(예: 목록 모으기 → 자세한 내용 모으기 → 합쳐서 요약) 단계마다 따로 시키세요.", "cost": FREE},
                 {"title": "범위 줄이기", "how": "처음에는 대상 수를 줄여(예: 상위 50개 → 5개) 성공시킨 뒤 고용하고, 매크로로 넓히세요.", "cost": FREE},
                 {"title": "메뉴 이름 적기", "how": "들어갈 화면 주소·메뉴·탭 이름을 업무 설명에 적으면 헤매는 판단이 줄어듭니다.", "cost": FREE}]
    elif code == "blocked":
        if any(not v.get("allowed") for v in d.get("view_domains") or []):
            opts.append({"title": "조회 화면 허용 켜기", "how": "막힌 곳이 단순 조회 화면이면 '왜 멈췄나요'의 [이 사이트 조회 화면 허용]을 켜고 다시 시도하세요.", "cost": FREE})
        opts.append({"title": "다른 경로 알려 주기", "how": "거래 화면을 거치지 않는 메뉴(예: 상세 화면의 정보 탭) 이름을 업무 설명에 적으세요.", "cost": FREE})
    elif code == "loop":
        opts.append({"title": "누를 메뉴 적기", "how": "AI가 같은 곳을 되풀이했습니다. 눌러야 할 메뉴·탭 이름을 업무 설명에 적으세요.", "cost": FREE})
    elif code == "needs_login":
        opts.append({"title": "로그인하기", "how": "아이디·비밀번호를 넣거나 [로그인 창 열기]로 직접 로그인한 뒤 다시 시도하세요.", "cost": FREE})
    elif code == "partial":
        unmet = [c.get("condition") for c in out.get("checklist") or [] if c.get("done") is not True]
        opts.append({"title": "못 한 조건 구체화", "how": "확인하지 못한 조건" + (f"({', '.join(map(str, unmet[:3]))})" if unmet else "")
                     + "을 화면의 어느 메뉴·필터로 확인하는지 적어 주세요.", "cost": FREE})
    else:
        opts.append({"title": "설명 보완", "how": "시작 주소가 맞는지, 업무 설명의 용어가 화면 글자와 같은지 확인해 고쳐 주세요.", "cost": FREE})
    if code in ("step_limit", "loop"):
        opts.append({"title": "판단 한도 늘리기", "how": "한도를 더 늘릴 수 있지만 한 번 시킬 때 AI 비용이 커집니다. 나누기로 안 될 때만 쓰세요.", "cost": MORE})
    new_goal, say, todo = _rule_next(out, code, d)
    return {"cause": cause, "progress": _progress(out), "options": opts[:4], "new_goal": new_goal, "say": say,
            "user_todo": todo, "split_goals": [], "retry_ok": True, "missing": "", "by": "rule"}


def _stop_advice(out: dict, base: dict, why: str, cause: str, todo: str = "") -> dict:
    """다시 실행을 권하지 않는 결과 (AI를 부르지 않음)."""
    return {**base, "cause": cause, "say": why, "user_todo": todo, "retry_ok": False, "missing": why}


def _rule_next(out: dict, code: str, d: dict) -> tuple[str, str, str]:
    """규칙으로 정한 다음 실행: (고친 지시문, 팀장에게 할 말, 팀장이 먼저 할 일)."""
    goal = str(out.get("goal") or "").strip()
    add: list[str] = []
    todo = ""
    if code in ("step_limit", "loop"):
        cnt: dict[str, int] = {}
        for s in out.get("steps") or []:
            if s.get("action") == "클릭" and s.get("target"):
                cnt[s["target"]] = cnt.get(s["target"], 0) + 1
        # 꼭 필요한 메뉴일 수도 있어 '누르지 말라'가 아니라 '한 번만'으로 적는다
        again = [k for k, n in sorted(cnt.items(), key=lambda x: -x[1]) if n >= 3 and len(k) >= 2][:5]
        if again:
            add.append(f"지난번에 여러 번 오간 메뉴({', '.join(again)})는 한 번만 누르고, 같은 메뉴 사이를 오가지 않는다.")
        add.append("목표의 핵심 결과(표 모으기·파일 만들기)부터 하고, 찾지 못한 것은 체크리스트에 못 함으로 적고 마친다.")
    elif code == "partial":
        unmet = [str(c.get("condition")) for c in out.get("checklist") or [] if c.get("done") is not True]
        if unmet:
            add.append(f"지난번에 확인하지 못한 조건({', '.join(unmet[:3])})을 먼저 확인한다. 화면에 없으면 못 함으로 적고 마친다.")
    elif code == "blocked":
        if any(not v.get("allowed") for v in d.get("view_domains") or []):
            todo = "막힌 곳이 단순 조회 화면이면 아래 '왜 멈췄나요'에서 [이 사이트 조회 화면 허용]을 먼저 켜 주세요."
        add.append("매수·주문 같은 거래 화면의 단추는 누르지 않고, 조회 메뉴·탭으로만 찾는다.")
    elif code == "needs_login":
        todo = "로그인 정보를 넣거나 [로그인 창 열기]로 직접 로그인해 주세요."
    if not goal:
        return "", "", todo
    new_goal = goal + ("\n" + "\n".join(add) if add else "")
    say = ("이렇게 바꿔서 다시 하겠습니다: " + " ".join(add)) if add else "같은 지시로 다시 하겠습니다."
    return new_goal, say, todo


def _fmt_steps(out: dict) -> str:
    return "\n".join(f"{s.get('step')}. [{s.get('action')}] {s.get('description') or s.get('target')}"
                     for s in (out.get("steps") or [])[-40:]) or "(없음)"


def advise(out: dict, use_ai: bool = True, max_steps: int = 40, prev: list[dict] | None = None) -> dict:
    """멈춘 근무 결과(out)를 보고 대체 방안을 만든다. AI 실패 시 규칙 결과.

    prev: 같은 업무의 앞선 시도 요약 [{goal, status, message, cause, ai_calls}] — 이미 실패한 방법을 또 내지 않게.
    """
    prev = prev or []
    base = rule_advice(out)
    d = out.get("detail") or {}
    err = _ai_error(out)
    if err:   # 크레딧 소진·한도 초과·키 오류: 다시 해도 같은 오류, 대안 분석도 AI 없이
        return _stop_advice(out, base, "AI 서비스 오류라 다시 실행해도 같은 오류가 납니다. AI 결제·한도를 먼저 확인하세요.",
                            f"AI 서비스가 요청을 거절했습니다: {err[:200]}",
                            "AI 서비스의 결제(선불 크레딧)·사용 한도·키를 확인하세요. 관리 화면 ⚙에서 다른 AI로 바꿀 수도 있습니다.")
    attempt = len(prev) + 1
    if attempt >= MAX_ATTEMPTS:   # 같은 업무를 여러 번 해도 안 됨: 더 이상 자동 재시도를 권하지 않는다
        total = out.get("ai_calls", 0) + sum(int(p.get("ai_calls") or 0) for p in prev)
        causes = [p["cause"] for p in prev if p.get("cause")] + [base["cause"]]
        return _stop_advice(out, base, f"같은 업무를 {attempt}번 시도했지만 끝내지 못해 자동 대안을 멈춥니다 (AI 호출 모두 {total}번). "
                            "지시를 고쳐 다시 돌리기보다, 업무를 더 작게 나누거나 이 부분을 직접 녹화해 매크로로 만드는 편이 비용이 적습니다.",
                            "여러 번 시도한 원인: " + " / ".join(c[:120] for c in causes[-3:]))
    if not use_ai or (d.get("code") or out.get("status")) in SKIP_AI:
        return base
    try:
        from analyzer import llm_client
        from analyzer.common import fill_prompt, load_prompt
        if not llm_client.is_configured():
            return base
        stop = {k: d.get(k) for k in ("code", "hint", "title", "url", "last", "error")}
        stop["message"] = out.get("message")
        prompt = fill_prompt(load_prompt("agent_advice"), GOAL=out.get("goal", ""), STOP=stop, STEPS=_fmt_steps(out),
                             TABLES="\n".join(base["progress"]) or "(없음)", RECENT="\n".join(d.get("recent") or []) or "(없음)",
                             BLOCKED=[{k: b.get(k) for k in ("target", "why")} for b in d.get("blocked") or []] or "(없음)",
                             MAX=str(max_steps), ATTEMPT=str(attempt), LIMIT=str(MAX_ATTEMPTS),
                             PREV=[{k: p.get(k) for k in ("goal", "status", "cause")} for p in prev] or "(처음 시도)")
        res = llm_client.generate_json(prompt, timeout=60)
    except Exception as e:   # AI가 안 되면 규칙 결과만
        base["ai_error"] = str(e).splitlines()[0][:200]
        return base
    if not isinstance(res, dict):
        return base
    # 검증: 형식이 맞는 것만 받고 빠진 곳은 규칙 값
    opts = [{"title": str(o.get("title", ""))[:40], "how": str(o.get("how", ""))[:300],
             "cost": MORE if "늘" in str(o.get("cost", "")) else FREE}
            for o in res.get("options") or [] if isinstance(o, dict) and o.get("how")][:4]
    # 조회 화면 허용처럼 화면 단추가 있는 방안은 규칙 쪽을 항상 남긴다
    must = [o for o in base["options"] if o["title"] == "조회 화면 허용 켜기"]
    return {"cause": str(res.get("cause") or base["cause"])[:500],
            "progress": [str(p)[:200] for p in res.get("progress") or [] if p][:6] or base["progress"],
            "options": (must + [o for o in opts if o["title"] != "조회 화면 허용 켜기"])[:4] if opts else base["options"],
            "new_goal": str(res.get("new_goal") or "").strip()[:2000] or base["new_goal"],
            "say": str(res.get("say") or "").strip()[:600] or base["say"],
            # 로그인·조회 허용처럼 사람이 꼭 해야 할 일은 AI가 빠뜨려도 규칙 값으로 남긴다
            "user_todo": str(res.get("user_todo") or "").strip()[:300] or base["user_todo"],
            "split_goals": [str(g)[:1500] for g in res.get("split_goals") or [] if str(g).strip()][:5],
            # 다시 해도 안 될 것(프로그램에 없는 기능 등)이면 다시 실행을 권하지 않는다
            "retry_ok": res.get("retry_ok") is not False, "missing": str(res.get("missing") or "")[:300], "by": "ai"}


def main() -> None:
    ap = argparse.ArgumentParser(description="멈춘 AI 직원 근무의 대체 방안")
    ap.add_argument("result", help="agent_result.json")
    ap.add_argument("--no-ai", action="store_true")
    a = ap.parse_args()
    out = json.loads(Path(a.result).read_text(encoding="utf-8"))
    print(json.dumps(advise(out, use_ai=not a.no_ai), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
