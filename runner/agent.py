"""AI 직접 조작 실행기 (1-B ②): 말로 받은 업무를 AI가 화면을 보며 한 단계씩 처리하고, 한 일을 매크로로 남긴다.

한 바퀴 = 화면 읽기(요소·데이터 후보·글자) → AI가 다음 동작 하나 결정 → 안전 규칙 검사 → 실행 → 기록.
- 요소는 화면에 실제로 있는 목록의 번호로만 고른다 (AI가 선택자를 지어내지 않음)
- 금융 거래·탈퇴는 runner.safety가 항상 막는다
- 데이터는 runner.collect가 화면 글자 그대로 읽고, 계산은 runner.calc가 한다 (AI는 계획만)
- 끝나면 macros/<id>.json(다음부터는 AI 없이 이 매크로로 근무) + 실행 기록(runs/<id>_<시각>/)

명령줄 시험: python -m runner.agent --goal "..." --url https://... [--show] [--max-steps 40] [--save 이름]
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from playwright.sync_api import Page, sync_playwright

from . import calc, collect, login, safety
from .common import ROOT, VIEWPORT, find_element, new_run_dir, robust_click, settle

MACROS_DIR = ROOT / "macros"
MAX_STEPS = 40   # AI 판단 횟수 한도
ACTION_NAME = {"click": "클릭", "fill": "입력", "select": "선택", "enter": "엔터", "goto": "이동",
               "scroll": "스크롤", "wait": "대기", "collect": "수집", "calculate": "계산", "login": "로그인"}

ELEMENTS_JS = r"""
() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim().slice(0, 50);
  const css = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const parts = []; let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body) {
      if (cur.id) { parts.unshift('#' + CSS.escape(cur.id)); break; }
      let p = cur.tagName.toLowerCase(); const par = cur.parentElement;
      if (par) { const same = [...par.children].filter((c) => c.tagName === cur.tagName); if (same.length > 1) p += `:nth-of-type(${same.indexOf(cur) + 1})`; }
      parts.unshift(p); cur = par;
    }
    return parts.join(' > ');
  };
  const out = []; const seen = new Set();
  const q = 'a[href], button, input, select, textarea, [role=button], [role=tab], [role=link], [role=option], [role=menuitem], '
    + '[role=menuitemradio], [role=menuitemcheckbox], [role=radio], [role=checkbox], [role=switch], [role=combobox], [role=treeitem], [onclick]';
  // 열린 메뉴·목록·대화상자 (페이지 끝에 붙는 경우가 많아 먼저 보여 준다)
  const POP = '[role=menu], [role=listbox], [role=dialog], [data-radix-popper-content-wrapper]';
  const shown = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width && r.height && st.visibility !== 'hidden' && st.display !== 'none'; };
  const pops = [...document.querySelectorAll(POP)].filter(shown);
  const inPop = (el) => pops.some((p) => p.contains(el));
  const all = [...document.querySelectorAll(q)];
  const rank = (el) => { const r = el.getBoundingClientRect(); return inPop(el) ? 0 : (r.bottom > 0 && r.top < innerHeight ? 1 : 2); };
  all.sort((a, b) => rank(a) - rank(b));   // 열린 메뉴 → 보이는 곳 → 화면 아래 (같은 묶음 안에서는 원래 순서)
  for (const el of all) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || el.type === 'hidden' || el.disabled) continue;
    const st = getComputedStyle(el); if (st.visibility === 'hidden' || st.display === 'none') continue;
    const label = (el.labels && el.labels[0] ? el.labels[0].innerText : '') || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '';
    const text = clean(el.tagName === 'INPUT' ? el.value : el.innerText);
    const key = el.tagName + text + label + Math.round(r.top / 20);
    if (seen.has(key)) continue; seen.add(key);
    out.push({tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || '', id: el.id || '', name: el.getAttribute('name') || '',
      type: el.tagName === 'INPUT' ? (el.type || 'text') : '', label: clean(label), text, title: clean(el.title),
      href: el.tagName === 'A' ? el.getAttribute('href') || '' : '',
      options: el.tagName === 'SELECT' ? [...el.options].map((o) => clean(o.text)).slice(0, 15) : undefined,
      in_view: r.bottom > 0 && r.top < innerHeight, in_popup: inPop(el),
      checked: el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-selected') === 'true' || !!el.checked,
      selector: css(el)});
    if (out.length >= 150) break;
  }
  return out;
}
"""


class AgentStop(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class Blocked(Exception):
    """안전 규칙에 막힌 동작 하나 — 근무를 끝내지 않고 AI에게 알려 다른 길을 찾게 한다."""
    def __init__(self, why: str, target: str, url: str):
        super().__init__(why)
        self.why, self.target, self.url = why, target, url


MAX_BLOCKS = 3   # 안전 규칙에 이만큼 막히면 멈춘다

# 멈춘 이유별 다음에 할 일 (사람에게 보여 줌)
STOP_HINT = {
    "blocked": "AI가 거래·결제로 보이는 곳만 계속 누르려 했습니다. 단순 조회 화면인데 막혔다면 아래 [이 사이트 조회 화면 허용]을 켜고 "
               "다시 시도하세요 (매수·주문하기·확인 같은 단추와 값 입력은 허용해도 계속 막힙니다).",
    "needs_login": "로그인이 필요합니다. 아이디·비밀번호를 넣거나 [로그인 창 열기]로 직접 로그인한 뒤 다시 시도하세요.",
    "loop": "같은 동작을 되풀이했습니다. 화면이 AI 예상과 다르게 움직입니다 — 누를 메뉴·탭 이름을 업무 설명에 적어 주면 잘 됩니다.",
    "step_limit": "정해진 횟수 안에 끝내지 못했습니다. 업무를 더 작게 나누거나, 들어갈 화면 주소·메뉴 이름을 설명에 적어 주세요.",
    "needs_human": "AI가 사람 판단이 필요하다고 했습니다. 아래 'AI가 남긴 말'을 보고 업무 설명을 보태 주세요.",
    "fail": "AI가 이 화면에서는 방법을 찾지 못했다고 했습니다. 시작 주소가 맞는지, 업무 설명이 화면 용어와 맞는지 확인하세요.",
    "partial": "AI는 끝냈다고 했지만 목표 조건 일부를 확인하지 못했습니다. 확인 못 한 조건을 더 구체적으로 적어 주세요.",
    "bad_answer": "AI 답이 형식에 맞지 않았습니다. 다시 시도하거나 더 좋은 AI 모델로 바꿔 보세요.",
    "rejected": "계산 방법을 승인하지 않아 멈췄습니다.",
    "error": "프로그램 오류로 멈췄습니다. 사이트가 열리는지, 인터넷 연결이 되는지 확인하세요.",
    "busy": "같은 사이트를 다른 근무나 로그인 창이 쓰고 있습니다. 그 일이 끝난 뒤 다시 시도하세요.",
}


def observe(page: Page) -> dict:
    """AI에게 보여 줄 지금 화면 정보."""
    settle(page)
    els = page.evaluate(ELEMENTS_JS)
    try:
        text = page.inner_text("body")
    except Exception:
        text = ""
    return {"url": page.url, "title": page.title(), "elements": els,
            "candidates": collect.candidates(page), "text": re.sub(r"\n{2,}", "\n", text)[:2500]}


def _fmt_elements(els: list[dict]) -> str:
    lines = []
    for i, e in enumerate(els):
        kind = e["role"] or (f"{e['tag']}[{e['type']}]" if e["type"] else e["tag"])
        bits = [e["text"] or e["label"] or e["title"] or e["name"] or e["id"] or "(글자 없음)"]
        if e["label"] and e["text"] and e["label"] != e["text"]:
            bits.append(f"라벨:{e['label']}")
        if e.get("options"):
            bits.append("선택지:" + "/".join(e["options"][:8]))
        mark = (" [열린 메뉴 안]" if e.get("in_popup") else "") + (" ✓선택됨" if e.get("checked") else "")
        lines.append(f"{i} · {kind} · {' · '.join(bits)}{mark}{'' if e['in_view'] else ' (화면 아래)'}")
    return "\n".join(lines) or "(없음)"


def _fmt_candidates(cands: list[dict], done: dict[str, str]) -> str:
    """done: 이미 모은 후보의 선택자 → 표 이름 (같은 표를 또 모으지 않게 표시)."""
    return "\n".join(f"{i} · {c['kind']} · {c['count']}행 · "
                     + (f"✅ '{done[c['selector']]}' 표로 모은 목록 — 같은 내용이면 다시 모으지 말 것. "
                        "페이지를 넘겨 내용이 바뀌었으면 collect하면 그 표에 이어 붙음. 지금 내용: " if c["selector"] in done else "")
                     + json.dumps(c["sample"][:3], ensure_ascii=False)[:400]
                     + (f" · 🔗 줄마다 링크 있음 (예: {next(x for x in c['links'] if x)[:80]})" if any(c.get("links") or []) else "")
                     for i, c in enumerate(cands)) or "(없음)"


def _hint(tables: dict, calculated: bool) -> str:
    """지금 상태에서 다음에 할 일 힌트 (가벼운 모델이 같은 일을 반복하지 않게)."""
    if not tables:
        return "아직 모은 표가 없습니다. 필요한 화면으로 이동하거나, 데이터 후보가 보이면 collect 하세요."
    if not calculated:
        return (f"이미 모은 표: {', '.join(f'{k}({len(v)}행)' for k, v in tables.items())}. 같은 내용을 다시 collect 하지 마세요 "
                "(여러 페이지로 나뉜 표는 다음 페이지로 넘긴 뒤 collect하면 이어 붙습니다). "
                "조건 거르기·계산·정렬이 필요하면 calculate, 다른 화면의 데이터가 더 필요하면 이동, 다 됐으면 finish.")
    return "계산 결과 표가 만들어졌습니다. 목표를 다 이뤘으면 finish 하세요."


def _fmt_tables(tables: dict) -> str:
    return "\n".join(f"- {name}: {len(rows)}행, 열 {list(rows[0].keys()) if rows else []}, 첫 행 "
                     + json.dumps(rows[0] if rows else {}, ensure_ascii=False)[:200] for name, rows in tables.items()) or "(없음)"


def decide(goal: str, history: list[str], tables: dict, obs: dict, done: dict, calculated: bool, left: int = 0) -> dict:
    from analyzer.common import fill_prompt, load_prompt
    from analyzer.llm_client import generate_json
    prompt = fill_prompt(load_prompt("agent"), GOAL=goal, HISTORY="\n".join(history[-14:]) or "(처음)", LEFT=str(left),
                         TABLES=_fmt_tables(tables), URL=obs["url"], TITLE=obs["title"], HINT=_hint(tables, calculated),
                         ELEMENTS=_fmt_elements(obs["elements"]), CANDIDATES=_fmt_candidates(obs["candidates"], done), TEXT=obs["text"])
    # 화면 직접 조작은 판단이 어려워 가벼운 모델로 넘기지 않는다 (좋은 모델이 없으면 멈추고 보고)
    res = generate_json(prompt, timeout=60, avoid_lite=os.getenv("LLM_AGENT_ALLOW_LITE", "").lower() not in ("1", "true", "yes"))
    if not isinstance(res, dict) or res.get("action") not in (*ACTION_NAME, "finish", "ask_human", "fail"):
        raise AgentStop("bad_answer", f"AI 답을 이해하지 못했습니다: {str(res)[:200]}")
    return res


def locator_of(e: dict) -> dict:
    """매크로에 남길 요소 찾기 정보 (runner.common.find_element 형식)."""
    return {"tag": e["tag"], "id": e["id"], "name": e["name"], "input_type": e["type"],
            "label": e["label"], "text": e["text"], "selector": e["selector"]}


def run_agent(goal: str, start_url: str, headless: bool = True, max_steps: int = MAX_STEPS,
              approve: Callable[[str, dict], bool] | None = None, log: Callable[[str], None] = print,
              user_data_dir: str | None = None, login_info: dict | None = None,
              prev_runs: list[str] | None = None) -> dict:
    """업무 목표를 AI가 직접 처리. 돌려주는 값: {status, message, steps(매크로 형식), tables, outputs, run_dir}.

    approve(kind, info): 사람 확인이 필요한 순간 (지금은 kind='calculate' — 계산 계획 결재). 없으면 자동 승인.
    status: done | needs_human | failed | blocked | step_limit
    """
    run_dir = new_run_dir("agent")
    steps: list[dict] = []
    history: list[str] = []
    tables: dict[str, list[dict]] = {}
    outputs: list[str] = []
    out = {"status": "failed", "message": "", "steps": steps, "tables": {}, "outputs": outputs,
           "run_dir": str(run_dir), "goal": goal, "start_url": start_url, "ai_calls": 0,
           "prev_runs": list(prev_runs or []), "attempt": len(prev_runs or []) + 1}   # 같은 업무를 몇 번째 다시 하는지
    blocks: list[dict] = []   # 안전 규칙에 막힌 동작들
    last: dict = {}           # 마지막으로 하려던 동작 (멈춘 이유 설명용)
    stop = {"code": ""}

    def add_step(action: str, target: str, desc: str, page_url: str, **extra) -> None:
        steps.append({"step": len(steps) + 1, "action": action, "target": target, "value": extra.pop("value", ""),
                      "description": desc, "page_url": page_url, "changes_data": False, "by": "agent", **extra})
    add_step.steps = steps   # _act에서 앞 단계를 찾을 수 있게
    add_step.login = login_info   # 이번 근무에만 쓰는 아이디·비밀번호 (AI에게는 보내지 않음)

    with sync_playwright() as p:
        # 로그인 기억: 사이트별 브라우저 저장 공간으로 일한다 (사람이 한 번 로그인해 두면 로그인된 상태)
        udir = user_data_dir or str(login.profile_dir(start_url))
        try:
            ctx = p.chromium.launch_persistent_context(udir, headless=headless, viewport=VIEWPORT,
                                                       accept_downloads=True, locale="ko-KR")
        except Exception as e:
            out.update(status="failed", message="이 사이트의 브라우저 저장 공간을 다른 근무(또는 로그인 창)가 쓰고 있습니다. "
                                                 f"그 일이 끝난 뒤 다시 시도하세요. ({str(e).splitlines()[0][:80]})")
            out["detail"] = {"code": "busy", "hint": STOP_HINT["busy"], "url": start_url, "error": str(e).splitlines()[0][:300]}
            (run_dir / "agent_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
            return out
        browser = None
        login.restore_state(ctx, start_url)   # 세션 쿠키까지 저장해 둔 로그인 상태 넣기
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            why = safety.check("이동", None, start_url)
            if why:
                blocks.append({"why": why, "target": f"시작 주소 {start_url}", "url": start_url,
                               "domain": login.domain_of(start_url)})
                raise AgentStop("blocked", "시작 주소가 거래·결제 화면으로 보여 시작하지 않았습니다.")
            page.goto(start_url, wait_until="domcontentloaded", timeout=40000)
            add_step("이동", start_url, f"{start_url} 에 접속한다", start_url, value=start_url)
            history.append(f"1. 이동 {start_url} → 성공")
            repeat = {}
            clicks: dict[tuple, int] = {}   # (화면 주소, 누른 글자) → 횟수
            for turn in range(max_steps):
                obs = observe(page)
                done = {s["collect"]["selector"]: s["collect"]["name"] for s in steps if s["action"] == "수집"}
                d = decide(goal, history, tables, obs, done, any(s["action"] == "계산" for s in steps), max_steps - turn - 1)
                out["ai_calls"] += 1
                act = d["action"]
                last.clear()
                last.update(turn=turn + 1, action=ACTION_NAME.get(act, act), thought=str(d.get("thought") or "")[:300],
                            url=obs["url"], title=obs["title"], value=str(d.get("value") or d.get("url") or "")[:100])
                if isinstance(d.get("element"), int) and 0 <= d["element"] < len(obs["elements"]):
                    e = obs["elements"][d["element"]]
                    last["target"] = (e["text"] or e["label"] or e["title"] or e["name"] or e["id"] or e["tag"])[:60]
                log(f"[AI {turn + 1:02d}] {act} — {d.get('thought', '')[:120]}")
                if act == "finish":
                    # 완료 보고 검증: 조건 체크리스트에 못 한 것이 있거나, 결과 표가 없거나 0행이면 '완료'로 보고하지 않는다
                    checks = [c for c in (d.get("checklist") or []) if isinstance(c, dict)]
                    unmet = [str(c.get("condition", ""))[:80] for c in checks if c.get("done") is not True]
                    out["checklist"] = checks
                    calc_steps = [s for s in steps if s["action"] == "계산"]
                    last_rows = len(tables.get(calc_steps[-1]["calc"]["as"], [])) if calc_steps else None
                    if not checks:
                        out.update(status="partial", message="완료라고 했지만 목표의 조건을 어떻게 확인했는지 밝히지 않아 완료로 인정하지 않았습니다. "
                                                              "설명을 더 구체적으로 해서 다시 시도해 주세요.")
                    elif unmet:
                        out.update(status="partial", message="목표 중 확인하지 못한 조건이 있습니다: " + " / ".join(unmet))
                    else:
                        out.update(status="done", message=d.get("message") or "업무를 마쳤습니다.")
                        if last_rows == 0:
                            out["message"] += " (참고: 조건에 맞는 결과가 0건입니다)"
                    break
                if act == "fail" and turn < 3 and not getattr(add_step, "pushed_back", False):
                    # 너무 일찍 포기하면 한 번은 되돌려 보낸다 (가벼운 모델이 버튼을 눌러 보지도 않고 포기하는 문제)
                    add_step.pushed_back = True
                    clicks = [e["text"] for e in obs["elements"] if re.search(r"필터|조건|설정|직접|더보기|기간|추가|검색", e["text"] or "")][:8]
                    history.append(f"{len(history) + 1}. (팀장 메모) 아직 포기하지 마세요. 관련 있어 보이는 버튼을 먼저 눌러 확인하세요"
                                   + (f": {', '.join(clicks)}" if clicks else ""))
                    log("   ↩ 너무 일찍 포기해서 한 번 더 확인하게 함")
                    continue
                if act in ("ask_human", "fail"):
                    stop["code"] = "needs_human" if act == "ask_human" else "fail"
                    out.update(status="needs_human" if act == "ask_human" else "failed",
                               message=d.get("message") or "사람의 확인이 필요합니다.")
                    break
                # 같은 화면에서 같은 요소(글자)에 같은 동작일 때만 반복으로 센다 (번호만 같고 화면이 다르면 다른 동작)
                # 화면 글자도 함께 본다: '다음 페이지'·collect를 되풀이해도 내용이 바뀌면 반복이 아님
                key = json.dumps([act, obs["url"], last.get("target", d.get("element")), d.get("value"), d.get("url"),
                                  hash(obs["text"])], ensure_ascii=False)
                repeat[key] = repeat.get(key, 0) + 1
                if repeat[key] > 3:
                    raise AgentStop("loop", "같은 동작을 계속 반복해서 멈췄습니다. 화면이 AI가 예상한 대로 바뀌지 않습니다.")
                desc = (d.get("description") or "").strip()
                try:
                    note = _act(page, d, obs, tables, run_dir, outputs, add_step, desc, approve, log)
                    if act == "click" and last.get("target"):   # 같은 화면에서 메뉴를 오가는지 알려 준다
                        k = (obs["url"].split("?")[0], last["target"])
                        clicks[k] = clicks.get(k, 0) + 1
                        here = sum(n for (u, _), n in clicks.items() if u == k[0])
                        if clicks[k] >= 2 or here >= 5:
                            note += (f" (이 화면에서 '{k[1]}' {clicks[k]}번째, 이 화면 클릭 모두 {here}번 — 메뉴·정렬을 오가지 말 것. "
                                     "데이터 후보가 안 잡히면 scroll하거나, 다른 화면으로 가거나, 없으면 finish/fail로 보고)")
                    history.append(f"{len(history) + 1}. {ACTION_NAME.get(act, act)} {note} → 성공")
                except AgentStop:
                    raise
                except Blocked as b:   # 안전 규칙: 근무를 끝내지 않고 AI에게 알려 다른 길을 찾게 한다
                    blocks.append({"why": b.why, "target": b.target, "url": b.url, "domain": login.domain_of(b.url),
                                   "thought": last.get("thought", "")})
                    history.append(f"{len(history) + 1}. {ACTION_NAME.get(act, act)} 막힘(안전 규칙): {b.why} "
                                   "— 이 동작은 다시 시도해도 막힙니다. 거래·결제가 아닌 다른 메뉴·탭·링크로 목표를 이룰 방법을 찾고, "
                                   "없으면 ask_human으로 알릴 것")
                    log(f"   ⛔ {b.why} ({len(blocks)}/{MAX_BLOCKS})")
                    if len(blocks) >= MAX_BLOCKS:
                        raise AgentStop("blocked", f"안전 규칙에 {len(blocks)}번 막혀 멈췄습니다. 다른 길을 찾지 못했습니다.")
                except Exception as e:   # 한 동작이 실패해도 AI에게 알려 다른 길을 찾게 한다
                    msg = str(e).splitlines()[0][:160]
                    history.append(f"{len(history) + 1}. {ACTION_NAME.get(act, act)} 실패: {msg}")
                    log(f"   ⚠ {msg}")
            else:
                stop["code"] = "step_limit"
                out.update(status="step_limit", message=f"{max_steps}번 안에 끝내지 못했습니다. 업무 설명을 더 구체적으로 해 주세요.")
        except AgentStop as e:
            stop["code"] = e.code
            out.update(status={"blocked": "blocked", "needs_login": "needs_login"}.get(e.code, "failed"), message=e.message)
            if e.code == "needs_login":
                out["login_domain"] = login.domain_of(page.url)
        except Exception as e:
            stop["code"] = "error"
            stop["error"] = str(e).splitlines()[0][:300]
            out.update(status="failed", message=f"실행 오류: {str(e).splitlines()[0][:200]}")
        finally:
            if out["status"] != "done":
                out["detail"] = _detail(out, stop, last, blocks, history, page)
            try:
                page.screenshot(path=str(run_dir / "last.jpg"), type="jpeg", quality=70)
            except Exception:
                pass
            login.save_state(ctx, start_url)   # 근무 중 로그인했으면 다음 근무 때도 쓰도록
            ctx.close()
            if browser:
                browser.close()
    prev = _prev_summaries(out["prev_runs"])
    if out["status"] != "done":   # 끝내지 못했으면 원인과 대체 방안 (AI 1번, 안 되면 규칙)
        from analyzer.agent_advice import advise
        out["tables"] = tables
        out["advice"] = advise(out, max_steps=max_steps, prev=prev)
        if out["advice"].get("by") == "ai":
            out["ai_calls"] += 1
        log(f"대체 방안: {out['advice']['cause'][:120]}")
    out["ai_calls_total"] = out["ai_calls"] + sum(int(p.get("ai_calls") or 0) for p in prev)   # 이 업무에 쓴 AI 호출 합계
    out["tables"] = {k: v[:200] for k, v in tables.items()}
    (run_dir / "agent_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    log(f"결과: {out['status']} — {out['message']} (AI 호출 {out['ai_calls']}번, 단계 {len(steps)}개)")
    return out


def _detail(out: dict, stop: dict, last: dict, blocks: list, history: list, page: Page) -> dict:
    """멈춘 이유를 사람이 알 수 있게 자세히 모은다: 어디서, 무엇을 하려다, 왜, 다음에 할 일."""
    code = stop.get("code") or ("partial" if out["status"] == "partial" else out["status"])
    try:
        url, title = page.url, page.title()
    except Exception:
        url, title = last.get("url", ""), last.get("title", "")
    det = {"code": code, "hint": STOP_HINT.get(code, ""), "url": url, "title": title,
           "last": dict(last), "recent": history[-6:], "blocked": blocks[-MAX_BLOCKS:], "turns": out.get("ai_calls", 0)}
    if stop.get("error"):
        det["error"] = stop["error"]
    doms = sorted({b["domain"] for b in blocks if b.get("domain")})
    if doms:
        det["view_domains"] = [{"domain": d, "allowed": d in safety.view_allowed()} for d in doms]
    return det


def _prev_summaries(names: list[str]) -> list[dict]:
    """앞선 시도들의 요약 (대안 분석이 이미 실패한 방법을 또 내지 않게, 사용한 AI 호출 합계)."""
    out = []
    for n in names[-5:]:
        try:
            r = json.loads((ROOT / "runs" / n / "agent_result.json").read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append({"goal": str(r.get("goal", ""))[:600], "status": r.get("status"), "message": str(r.get("message", ""))[:200],
                    "cause": str((r.get("advice") or {}).get("cause", ""))[:300], "ai_calls": r.get("ai_calls", 0)})
    return out


def steps_of(add_step) -> list[dict]:
    return add_step.steps


def _screen_sig(page: Page) -> tuple:
    """화면이 바뀌었는지 비교용: 주소 + 보이는 글자 + 열린 메뉴 수."""
    try:
        return page.url, page.evaluate("() => document.body.innerText.length + ':' + "
                                       "document.querySelectorAll('[role=menu],[role=listbox],[role=dialog]').length + ':' + "
                                       "document.body.innerText.slice(0, 3000)")
    except Exception:
        return page.url, ""


def _el(obs: dict, d: dict) -> dict:
    i = d.get("element")
    if not isinstance(i, int) or not 0 <= i < len(obs["elements"]):
        raise ValueError(f"요소 번호 {i}가 화면 목록에 없습니다")
    return obs["elements"][i]


def _act(page: Page, d: dict, obs: dict, tables: dict, run_dir: Path, outputs: list, add_step, desc: str,
         approve, log) -> str:
    act, url = d["action"], obs["url"]
    if act in ("click", "fill", "select", "enter"):
        e = _el(obs, d)
        name = e["text"] or e["label"] or e["title"] or e["name"] or e["id"] or e["tag"]
        kor = ACTION_NAME[act]
        why = safety.check("클릭" if act in ("click", "enter") else ("선택" if act == "select" else "입력"), e, url)
        if why:
            raise Blocked(why, f"{kor} '{name}'" + (f" (주소 {e['href']})" if e.get("href") else ""), url)
        if not e.get("in_popup") and any(x.get("in_popup") for x in obs["elements"]):
            page.keyboard.press("Escape")   # 열린 메뉴 밖을 누르면 클릭이 메뉴 닫기로만 쓰인다 → 먼저 닫음
            page.wait_for_timeout(300)
        loc, _ = find_element(page, locator_of(e), timeout_ms=3000)
        if loc is None:
            raise ValueError(f"'{name}' 요소를 찾지 못했습니다")
        value = str(d.get("value") or "")
        before = _screen_sig(page)
        if act == "click":
            robust_click(loc)
        elif act == "fill":
            loc.fill(value)
        elif act == "select":
            loc.select_option(label=value)
        else:
            loc.press("Enter")
        settle(page)
        page.wait_for_timeout(400)
        add_step(kor, name, desc or f"'{name}'을(를) {kor}한다", url, value=value, locator=locator_of(e))
        same = act == "click" and _screen_sig(page) == before
        return (f"'{name}'" + (f" = {value}" if value else "")
                + (" (눌렀지만 화면이 바뀌지 않음 — 같은 것을 또 누르지 말고 다른 항목·방법을 찾을 것)" if same else ""))
    if act == "login":
        # AI는 로그인 칸 번호만 고르고, 아이디·비밀번호는 코드가 넣는다 (AI·기록에는 남기지 않음)
        lg = d.get("login") or {}
        els = {k: _el(obs, {"element": lg.get(k)}) for k in ("id_element", "pw_element", "submit_element")}
        domain = login.domain_of(url)
        cred = add_step.login if add_step.login and add_step.login.get("user") else None
        cred = (cred["user"], cred["password"]) if cred else login.get_cred(domain)
        if not cred:
            raise AgentStop("needs_login", f"{domain} 로그인 정보(아이디·비밀번호)가 필요합니다. "
                                           "입력해 주시면 이어서 하겠습니다. 휴대폰·앱 인증이면 [로그인 창 열기]로 직접 로그인해 주세요.")
        why = safety.check("클릭", els["submit_element"], url)
        if why:
            raise Blocked(why, f"로그인 단추 '{els['submit_element'].get('text') or ''}'", url)
        for key, val, var in (("id_element", cred[0], "아이디"), ("pw_element", cred[1], "비밀번호")):
            loc, _ = find_element(page, locator_of(els[key]), timeout_ms=3000)
            if loc is None:
                raise ValueError("로그인 칸을 찾지 못했습니다")
            loc.fill(val)
            add_step("입력", var, f"{var}를 입력한다", url, value="{{" + var + "}}", locator=locator_of(els[key]),
                     login_domain=domain)
        loc, _ = find_element(page, locator_of(els["submit_element"]), timeout_ms=3000)
        if loc is None:
            raise ValueError("로그인 버튼을 찾지 못했습니다")
        loc.click(timeout=8000)
        settle(page)
        page.wait_for_timeout(800)
        name = els["submit_element"]["text"] or "로그인"
        add_step("클릭", name, desc or f"'{name}' 버튼을 눌러 로그인한다", url, locator=locator_of(els["submit_element"]))
        return f"{domain} 로그인 (아이디·비밀번호는 기록하지 않음)"
    if act == "goto":
        target = str(d.get("url") or "")
        if not target.startswith("http"):
            target = re.sub(r"/+$", "", re.match(r"https?://[^/]+", url).group(0)) + "/" + target.lstrip("/")
        why = safety.check("이동", None, target)
        if why:
            raise Blocked(why, f"이동 {target}", target)
        page.goto(target, wait_until="domcontentloaded", timeout=40000)
        add_step("이동", target, desc or f"{target} 로 이동한다", url, value=target)
        return target
    if act == "scroll":
        page.mouse.wheel(0, 2500)
        page.wait_for_timeout(900)
        add_step("스크롤", "화면", desc or "화면을 아래로 내린다", url, value="2500")
        return "아래로"
    if act == "wait":
        page.wait_for_timeout(1500)
        return "1.5초"
    if act == "collect":
        c = d.get("collect") or {}
        i = c.get("candidate")
        if not isinstance(i, int) or not 0 <= i < len(obs["candidates"]):
            raise ValueError(f"데이터 후보 {i}가 없습니다")
        cand = obs["candidates"][i]
        prev = next((s["collect"] for s in steps_of(add_step)
                     if s["action"] == "수집" and s["collect"]["selector"] == cand["selector"]), None)
        if prev and prev["name"] in tables:
            # 같은 자리의 목록: 페이지를 넘겨 내용이 바뀌었으면 같은 표에 이어 붙이고, 같으면 막는다
            name, cols = prev["name"], prev["columns"]
            rows = collect.read_rows(page, cand["selector"], cand["kind"], cand.get("item", ""), cols, link_column=prev.get("link_column", "")) or []
            have = tables[name]
            new = [r for r in rows if r not in have]
            if not new:
                raise ValueError(f"화면 목록이 이미 모은 '{name}' 표와 같습니다. 다음 페이지로 넘긴 뒤 모으거나, calculate·finish 하세요")
            tables[name] = have + new
            collect.save_csv(tables[name], run_dir / f"{re.sub(r'[^0-9A-Za-z가-힣_]+', '_', name)}.csv")
            add_step("수집", name, desc or f"다음 페이지 목록을 '{name}' 표에 이어 붙인다 (+{len(new)}행)", url,
                     collect={**prev, "append": True})
            log(f"   📋 '{name}' +{len(new)}행 이어 붙임 (모두 {len(tables[name])}행)")
            return f"'{name}' 표에 {len(new)}행 이어 붙임 (모두 {len(tables[name])}행)"
        cols = [str(x).strip() for x in (c.get("columns") or [])]
        if not any(cols):
            raise ValueError("열 이름(columns)이 없습니다")
        name = str(c.get("name") or f"표{len(tables) + 1}").strip()
        link_col = str(c.get("link_column") or "").strip()[:30]
        rows = collect.read_rows(page, cand["selector"], cand["kind"], cand.get("item", ""), cols, link_column=link_col)
        if not rows:
            raise ValueError("데이터를 읽지 못했습니다 (0행)")
        tables[name] = rows
        fname = f"{re.sub(r'[^0-9A-Za-z가-힣_]+', '_', name)}.csv"
        collect.save_csv(rows, run_dir / fname)
        info = {"name": name, "selector": cand["selector"], "kind": cand["kind"], "item": cand.get("item", ""), "columns": cols,
                "link_column": link_col}
        same = next((s for s in steps_of(add_step) if s["action"] == "수집" and s["collect"]["name"] == name), None)
        if same:   # 같은 표를 다시 모으면 앞 단계를 바꾼다 (같은 일을 두 번 하지 않게)
            same["collect"], same["page_url"] = info, url
            return f"'{name}' {len(rows)}행 (이미 모은 표를 새로 읽음 — 다시 모을 필요 없음)"
        outputs.append(fname)
        add_step("수집", name, desc or f"화면의 목록을 '{name}' 표로 모은다 ({len(rows)}행)", url, collect=info)
        log(f"   📋 '{name}' {len(rows)}행 수집: {json.dumps(rows[0], ensure_ascii=False)[:150]}")
        return f"'{name}' {len(rows)}행"
    if act == "calculate":
        c = d.get("calculate") or {}
        src, plan = c.get("table"), calc.normalize(c.get("plan"))
        if src not in tables:
            raise ValueError(f"'{src}' 표가 없습니다 (있는 표: {', '.join(tables) or '없음'})")
        problems = calc.validate(plan, calc._cols(tables[src]), tables)
        if problems:
            raise ValueError("계산 계획 문제: " + " / ".join(problems)[:300])
        lines = calc.describe(plan)
        if approve and not approve("calculate", {"table": src, "plan": plan, "describe": lines}):
            raise AgentStop("rejected", "팀장님이 계산 방법을 승인하지 않았습니다.")
        result = calc.run(plan, tables[src], tables)
        name = str(c.get("as") or "결과").strip()
        tables[name] = result
        fname = f"{re.sub(r'[^0-9A-Za-z가-힣_]+', '_', name)}.xlsx"
        calc.save_xlsx(result, run_dir / fname, name)
        outputs.append(fname)
        add_step("계산", name, desc or f"'{src}' 표를 계산해 '{name}' 표를 만든다", "",
                 calc={"table": src, "plan": plan, "as": name, "describe": lines})
        log(f"   🧮 '{name}' {len(result)}행: " + " / ".join(lines)[:200])
        return f"'{name}' {len(result)}행 ({' / '.join(lines)[:150]})"
    raise ValueError(f"모르는 동작 {act}")


def save_macro(out: dict, name: str) -> Path:
    """AI가 한 일을 매크로로 저장 (다음 근무부터는 AI 없이 이 매크로로)."""
    mid = f"{re.sub(r'[^0-9A-Za-z가-힣_]+', '_', name).strip('_')}_{datetime.now():%Y%m%d_%H%M%S}"
    variables = []
    domain = next((s.get("login_domain") for s in out["steps"] if s.get("login_domain")), None)
    if domain:   # 로그인 단계가 있으면 아이디·비밀번호 변수 (값은 Windows 자격 증명 관리자 또는 근무 때 입력)
        variables = [{"name": n, "type": "login", "field": f, "domain": domain, "default_rule": "로그인 정보",
                      "recorded_value": "***" if f == "password" else "", "description": f"{domain} 로그인 {n}"}
                     for n, f in (("아이디", "user"), ("비밀번호", "password"))]
    macro = {"id": mid, "name": name, "kind": "web", "source": "agent", "goal": out["goal"],
             "start_url": out["start_url"], "created_at": datetime.now().isoformat(timespec="seconds"),
             "variables": variables, "steps": out["steps"]}
    MACROS_DIR.mkdir(exist_ok=True)
    path = MACROS_DIR / f"{mid}.json"
    path.write_text(json.dumps(macro, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main() -> None:
    ap = argparse.ArgumentParser(description="AI 직접 조작 실행기 (시험용)")
    ap.add_argument("--goal", default="")
    ap.add_argument("--goal-file", default="", help="업무 지시문 파일 (관리 화면이 넘김, 읽은 뒤 지움)")
    ap.add_argument("--login-file", default="", help="이번 근무용 로그인 정보 JSON {user, password} (읽은 뒤 지움)")
    ap.add_argument("--url", required=True)
    ap.add_argument("--show", action="store_true", help="브라우저 창 보이기")
    ap.add_argument("--max-steps", type=int, default=MAX_STEPS)
    ap.add_argument("--prev", default="", help="같은 업무의 앞선 시도 실행 폴더 이름들 (쉼표로 구분)")
    ap.add_argument("--save", default="", help="성공하면 이 이름으로 매크로 저장")
    a = ap.parse_args()
    goal = a.goal
    if a.goal_file:
        gp = Path(a.goal_file)
        goal = gp.read_text(encoding="utf-8")
        gp.unlink(missing_ok=True)
    if not goal.strip():
        ap.error("--goal 또는 --goal-file이 필요합니다")
    login_info = None
    if a.login_file:   # 이번 근무에만 쓰는 아이디·비밀번호 (읽고 바로 지움)
        lp = Path(a.login_file)
        login_info = json.loads(lp.read_text(encoding="utf-8"))
        lp.unlink(missing_ok=True)
    t = time.time()
    out = run_agent(goal, a.url, headless=not a.show, max_steps=a.max_steps, login_info=login_info,
                    prev_runs=[x for x in a.prev.split(",") if re.fullmatch(r"agent_[0-9_]+", x)])
    print(f"걸린 시간 {time.time() - t:.0f}초 · 결과 파일 {out['outputs']}")
    if a.save and out["status"] == "done":
        print("매크로 저장:", save_macro(out, a.save))
    print(f"AGENT_JSON={Path(out['run_dir']) / 'agent_result.json'}")
    sys.exit(0 if out["status"] == "done" else 1)


if __name__ == "__main__":
    main()
