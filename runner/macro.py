"""매크로 실행 (v3: 변수 매크로, v4: + 실패 감지·데이터 변경 확인).

실행:
  python -m runner.macro macros/<id>.json --var 기준일자=2026-11-20
옵션:
  --var 이름=값      변수 값 지정 (여러 번 가능). 없으면 기본값 규칙으로 계산
  --yes              실행 전 y/n 확인 생략
  --allow-changes    저장·등록 같은 데이터 변경 단계를 묻지 않고 실행
  --no-checks        v3 방식(실패 감지·변경 확인 없이 실행). 평가 비교용
  --headless         브라우저 창 없이 실행
결과: runs/<id>_<타임스탬프>/result.json (v1과 같은 형식)
"""
import argparse
import getpass
import json
import re
import sys
from urllib.parse import urlparse
from pathlib import Path
from typing import Callable

from playwright.sync_api import Page, sync_playwright

from . import calc, collect, login, safety
from .common import (HUMAN_HANDOFF, STOP_HINTS, STOP_REASONS, VIEWPORT, detect_problem, error_reason, fail_screenshot,
                     find_element, finish_result, friendly_error, new_result, new_run_dir, page_messages,
                     robust_click, save_result, settle, stop_info, url_path, wait_decision)
from .dates import apply_rule
from analyzer.josa import fix_josa

VAR_PATTERN = re.compile(r"\{\{(.+?)\}\}")


class MacroError(RuntimeError):
    """실행 전 단계의 오류 (변수 누락 등)."""


class StopRun(Exception):
    """실행을 멈춰야 하는 상황. code는 STOP_REASONS의 키."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail


def load_macro(path: str | Path) -> dict:
    """매크로 JSON을 읽는다."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def resolve_variables(macro: dict, overrides: dict[str, str],
                      ask: Callable[[dict], str] | None = None) -> dict[str, str]:
    """변수 값 결정: 직접 지정 > 기본값 규칙 > (직접 입력이면) ask로 물어봄."""
    names = {v["name"] for v in macro["variables"]}
    unknown = set(overrides) - names
    if unknown:
        raise MacroError(f"매크로에 없는 변수입니다: {', '.join(sorted(unknown))} "
                         f"(사용 가능: {', '.join(sorted(names)) or '없음'})")
    values = {}
    for v in macro["variables"]:
        val = overrides.get(v["name"])
        if v.get("type") == "login" and not val:   # 로그인 정보: Windows 자격 증명 관리자에 저장돼 있으면 그 값
            cred = login.get_cred(v["domain"])
            if not cred:
                raise MacroError(f"{v['domain']} 로그인 정보가 없습니다. 근무 지시 때 아이디·비밀번호를 입력하거나 저장해 주세요.")
            values[v["name"]] = cred[0] if v.get("field") == "user" else cred[1]
            continue
        if val is None:
            val = apply_rule(v["default_rule"], v["recorded_value"])
        if val is None:
            if ask is None:
                raise MacroError(f"'{v['name']}' 값을 직접 입력해야 합니다. --var {v['name']}=값")
            val = ask(v)
        values[v["name"]] = val
    return values


def render(value: str, values: dict[str, str]) -> str:
    """'{{변수명}}'을 실제 값으로 바꾼다."""
    return VAR_PATTERN.sub(lambda m: values[m.group(1)], value or "")


def _is_secret(name: str) -> bool:
    return "비밀번호" in name or "password" in name.lower()


def display_values(values: dict[str, str]) -> dict[str, str]:
    """화면·로그용: 비밀번호 변수는 가린다."""
    return {k: ("***" if _is_secret(k) else v) for k, v in values.items()}


def _select(page: Page, step: dict, el, value: str) -> None:
    """드롭다운 또는 라디오 버튼에서 값을 고른다."""
    loc = step["locator"]
    if loc.get("input_type") == "radio":
        radio = page.locator(f'input[type="radio"][name="{loc.get("name", "")}"][value="{value}"]')
        if radio.count() != 1:
            radio = page.get_by_label(value, exact=True)
        if radio.count() != 1:
            raise StopRun("element_not_found", f"라디오 선택지 '{value}'")
        radio.check()
        return
    for kwargs in ({"label": value}, {"value": value}):
        try:
            el.select_option(**kwargs, timeout=2000)
            return
        except Exception:
            pass
    # 일부만 맞는 선택지 (예: '샘플IT서비스' → '샘플IT서비스 (IT)')
    options = el.locator("option").all_inner_texts()
    matches = [o for o in options if value in o]
    if len(matches) == 1:
        el.select_option(label=matches[0])
        return
    raise StopRun("element_not_found", f"드롭다운 선택지 '{value}'")


def run_macro(macro_path: str | Path, values: dict[str, str], headless: bool = False,
              checks: bool = True, allow_changes: bool = False,
              confirm: Callable[[dict], bool] | None = None,
              log: Callable[[str], None] = print,
              stop_before: int | None = None, on_stop: Callable[[Page], None] | None = None,
              control: Path | None = None, resume_from: int | None = None, resume_file: str | None = None,
              on_step: Callable[[Page, dict | None], None] | None = None, window_fix: Callable | None = None) -> dict:
    """매크로를 실행하고 결과 dict를 돌려준다.

    control: 실패하면 창을 닫지 않고 이 파일로 사람의 결정(다시 시도·건너뛰기·끝내기)을 기다린다 (관리 화면에서 실행할 때).
    resume_from/resume_file: 엑셀 매크로를 멈췄던 단계부터 '_중단' 파일로 이어서 실행.

    checks=True(v4): 페이지 확인, 0건·오류 메시지 감지, 데이터 변경 단계 확인
    confirm: 데이터 변경 단계 직전에 호출 (True면 실행). 없으면 allow_changes 값을 따른다.
    stop_before/on_stop: 그 단계 직전에 멈추고 on_stop(page)을 부른다 (웹 화면 구조 읽기용, 말로 고치기 ⑤)
    on_step: 웹 단계마다 실행 직전에 on_step(page, step), 끝에 on_step(page, None) (말로 고치기: 지금 화면 읽기)
             창 매크로는 page 대신 {"hwnd", "control"}
    window_fix: 창 매크로만 — 누르기·입력 직전에 window_fix(hwnd, step, 찾은 컨트롤)를 불러 대상을 바꿀 수 있다
                (말로 고치기: 프로그램 내용이 바뀌어 없어진 항목을 그 자리에서 맞춤)
    """
    macro = load_macro(macro_path)
    if macro.get("kind") == "excel":   # 엑셀 매크로는 Excel을 직접 조작하는 실행기로
        from .excel_macro import run_excel_macro
        return run_excel_macro(macro, macro_path, values, render, headless=headless, checks=checks, log=log,
                               resume_from=resume_from, resume_file=resume_file)
    if macro.get("kind") == "window":  # 창 녹화(PC 프로그램) 매크로는 접근성 기능으로 조작
        from .window_macro import run_window_macro
        return run_window_macro(macro, macro_path, values, render, log=log, control=control,
                                allow_changes=allow_changes, confirm=confirm, on_step=on_step, fix=window_fix)
    _bind_urls(macro, values)
    run_dir = new_run_dir(macro["id"])
    result = new_result("macro", str(macro_path), run_dir)
    result["version"] = "v4" if checks else "v3"
    result["variables"] = display_values(values)
    result["total"] = len(macro["steps"])

    tables: dict[str, list[dict]] = {}   # AI가 만든 매크로의 '수집' 단계가 모은 표
    by_agent = macro.get("source") == "agent"
    use_profile = by_agent and login.needs_profile(macro)   # 로그인이 필요 없는 공개 화면이면 따로 브라우저 (동시 근무 가능)
    with sync_playwright() as p:
        if use_profile:   # AI가 만든 매크로: 사이트별 로그인 기억(브라우저 저장 공간)으로 근무
            browser = None
            try:
                context = p.chromium.launch_persistent_context(
                    str(login.profile_dir(macro.get("start_url") or macro["steps"][0].get("value", ""))),
                    headless=headless, viewport=VIEWPORT, accept_downloads=True, locale="ko-KR")
            except Exception as e:
                raise MacroError("이 사이트의 브라우저 저장 공간을 다른 근무(또는 로그인 창)가 쓰고 있습니다. "
                                 f"그 일이 끝난 뒤 다시 시도하세요. ({str(e).splitlines()[0][:80]})")
            login.restore_state(context, macro.get("start_url") or macro["steps"][0].get("value", ""))
            page = context.pages[0] if context.pages else context.new_page()
        else:
            browser = p.chromium.launch(headless=headless)
            context = browser.new_context(viewport=VIEWPORT, accept_downloads=True, locale="ko-KR")
            page = context.new_page()

        # 🗂 새 탭·팝업 따라가기 + 어느 창에서 받든 다운로드 잡기 (사용자 제보: 링크가 새 탭으로 열리거나
        # '다운로드'가 팝업 창에서 일어나면 첫 탭만 보고 있어 다음 단계·파일을 못 찾음)
        opened: list[Page] = []
        tabs = {"downloads": []}

        def _watch(pg: Page) -> None:
            pg.on("download", lambda d: tabs["downloads"].append(d))
        _watch(page)
        context.on("page", lambda pg: (opened.append(pg), _watch(pg)))

        prev_step = None   # 바로 앞에서 실행한 단계 (링크를 눌렀는데 화면이 안 바뀐 경우 확인용)
        for step in macro["steps"]:
            n, action = step["step"], step["action"]
            if stop_before is not None and n == stop_before:
                settle(page)
                if on_stop:
                    on_stop(page)
                result["inspected_at"] = n
                break
            value = render(step.get("value", ""), values)
            shown = "***" if any(_is_secret(m) for m in VAR_PATTERN.findall(step.get("value", ""))) else value
            rec = {"step": n, "action": action, "target": step["target"], "value": shown,
                   "status": "성공", "message": ""}
            if step.get("skip"):   # 매크로 고치기에서 '건너뛰기'로 둔 단계
                rec.update(status="건너뜀", message="매크로 고치기에서 건너뛰도록 설정")
                result["steps"].append(rec)
                log(f"[{n:02d}] 건너뜀 {action:<4} {step['target']}")
                continue
            _notify(on_step, page, step)
            while True:   # 실패하면 (control이 있을 때) 사람의 결정을 기다려 같은 단계를 다시 하거나 건너뛴다
                page = _current_page(context, page, opened, log)
                rec = {"step": n, "action": action, "target": step["target"], "value": shown, "status": "성공", "message": ""}
                jumped = ""
                if checks:
                    try:
                        jumped = _follow_link(page, step, prev_step, by_agent, log)
                    except Exception:
                        jumped = ""
                nxt = next((s for s in macro["steps"][macro["steps"].index(step) + 1:] if not s.get("skip")), None)
                detail = _run_step(page, step, rec, value, n, action, checks, allow_changes, confirm, by_agent, run_dir, result, tables, tabs, nxt)
                if jumped:
                    rec["message"] = jumped + rec["message"]
                if rec["status"] == "실패" and rec.get("reason") in ("element_not_found", "unexpected_page"):
                    # 지금 탭에 없으면 열려 있는 다른 탭·팝업에서 찾아 본다 (최근 것부터)
                    for other in reversed([pg for pg in context.pages if pg is not page and not pg.is_closed()]):
                        rec2 = {"step": n, "action": action, "target": step["target"], "value": shown, "status": "성공", "message": ""}
                        d2 = _run_step(other, step, rec2, value, n, action, checks, allow_changes, confirm, by_agent, run_dir, result, tables, tabs, nxt)
                        if rec2["status"] != "실패":
                            page, rec, detail = other, rec2, d2
                            rec["message"] = ("(다른 탭에서 찾음) " + rec["message"]).strip()
                            break
                if rec["status"] == "실패" and checks and rec.get("reason") == "element_not_found":
                    try:   # 위치로만 기억한 링크가 화면 구성이 바뀌어 안 보임 → 다음 단계 화면 주소로 바로 간다
                        jumped = _jump_for_link(page, step, macro["steps"], log)
                    except Exception:
                        jumped = ""
                    if jumped:
                        rec.update(status="성공", message=jumped)
                        rec.pop("reason", None)
                if rec["status"] == "실패":
                    rec["screenshot"] = fail_screenshot(page, run_dir, n)
                    if control:
                        decision = wait_decision(control, run_dir, stop_info(step, rec, rec["reason"], detail), log)
                        if decision == "retry":
                            log(f"[{n:02d}] ↻ 같은 단계를 다시 시도합니다")
                            continue
                        if decision == "skip":
                            rec.update(status="건너뜀", message=rec["message"] + " → 사람이 처리하고 건너뜀")
                            rec.pop("reason", None)
                            break
                    result["stop"] = stop_info(step, rec, rec["reason"], detail)
                    result.update(stopped_at=n, stop_reason=rec["reason"],
                                  stop_message=f"{n}단계 '{result['stop']['description']}'에서 멈춤: {rec['message']} "
                                               f"→ {STOP_HINTS.get(rec['reason'], HUMAN_HANDOFF)}")
                break
            # 다운로드 단계가 아니어도 이 단계에서 파일이 내려받아졌으면 저장한다 (녹화 때 다운로드가 잡히지 않은 사이트·팝업)
            rec["message"] = (rec["message"] + _save_new_downloads(page, tabs, run_dir, result)).strip()
            result["steps"].append(rec)
            log(f"[{n:02d}] {rec['status']:<2} {action:<4} {step['target']} {rec['message']}")
            if step.get("_tied") and rec["status"] == "성공" and checks:
                try:
                    _learn_url(macro, step, page, log)
                except Exception:
                    pass
            prev_step = step
            if rec["status"] == "실패":
                log(f"\n⛔ {n}단계에서 멈췄습니다: {rec['message']}")
                if rec.get("screenshot"):
                    log(f"   화면: {run_dir / rec['screenshot']}")
                log(f"   {HUMAN_HANDOFF}")
                break
        else:
            if stop_before is None:
                settle(page)
                _notify(on_step, page, None)   # 마지막 화면
        if use_profile:   # 로그인 상태(세션 쿠키 포함)를 다음 근무를 위해 저장
            login.save_state(context, macro.get("start_url") or macro["steps"][0].get("value", ""))
        context.close()
        if browser:
            browser.close()

    finish_result(result)
    save_result(run_dir, result)
    log(f"총 {result['total']}단계 중 {result['succeeded']}단계 성공 → {run_dir / 'result.json'}")
    return result


def _current_page(context, page: Page, opened: list, log) -> Page:
    """지금 단계를 실행할 탭: 앞 단계에서 새 탭·팝업이 열렸으면 그쪽으로, 지금 탭이 닫혔으면 남은 탭 중 마지막으로."""
    fresh = [pg for pg in opened if not pg.is_closed()]
    opened.clear()
    if fresh:
        pg = fresh[-1]
        try:
            pg.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        log(f"     ↪ 새 탭/팝업으로 옮김: {_title(pg) or pg.url[:60]}")
        return pg
    if page.is_closed():
        alive = [pg for pg in context.pages if not pg.is_closed()]
        if alive:
            log(f"     ↪ 창이 닫혀 이전 탭으로 돌아감: {_title(alive[-1]) or alive[-1].url[:60]}")
            return alive[-1]
    return page


def _bind_urls(macro: dict, values: dict[str, str]) -> None:
    """녹화 때 주소 안에 변수 값이 들어 있으면(예: /wiki/서울특별시, ?code=005930) 이번 실행 값으로 바꿔 둔다.
    그래야 다른 값으로 실행해도 '예상과 다른 페이지'로 멈추지 않고, 바로 이동할 때도 맞는 화면으로 간다."""
    from urllib.parse import quote, quote_plus
    pairs = []
    for v in macro.get("variables", []):
        old, new = str(v.get("recorded_value") or ""), str(values.get(v["name"]) or "")
        if not old or not new or old == new or old == "***" or len(old) < 2 or (old.isdigit() and len(old) < 4):
            continue
        pairs += [(quote(old, safe=""), quote(new, safe="")), (quote_plus(old), quote_plus(new)), (old, new)]
    if not pairs:
        return
    for s in macro["steps"]:
        u = s.get("page_url") or ""
        for a, b in pairs:
            if a in u:
                u = u.replace(a, b)
        if u != (s.get("page_url") or ""):
            s["page_url"] = u
        # 누른 항목의 글자에 변수 값이 들어 있음(자동완성에서 '삼성전자 005930' 고르기 등) → 이번 값이 든 항목을 누른다.
        # 위치(선택자)로 찾으면 엉뚱한 항목을 누를 수 있어 쓰지 않음
        loc = s.get("locator") or {}
        if s.get("action") in ("클릭", "다운로드") and not loc.get("id"):
            for v in macro.get("variables", []):
                old, new = str(v.get("recorded_value") or ""), str(values.get(v["name"]) or "")
                if len(old) >= 2 and new and old != new and old != "***" and old in (loc.get("text") or ""):
                    s["locator"] = {k: x for k, x in loc.items() if k not in ("text", "selector")}
                    s["locator"]["text_value"] = new
                    s["_tied"] = True
                    break


def _learn_url(macro: dict, step: dict, page: Page, log) -> None:
    """값에 따라 고른 항목을 누른 뒤: 다음 화면 주소가 녹화 때와 한두 칸만 다르면(종목코드 005930→000660 등)
    그 바뀐 칸을 뒤 단계들의 녹화 주소에도 똑같이 적용한다."""
    later = [s for s in macro["steps"] if s["step"] > step["step"] and s.get("page_url")]
    if not later:
        return
    a, b = urlparse(later[0]["page_url"]), urlparse(page.url)
    if a.netloc != b.netloc or a.path == b.path:
        return
    pa, pb = a.path.split("/"), b.path.split("/")
    if len(pa) != len(pb):
        return
    diff = [(x, y) for x, y in zip(pa, pb) if x != y]
    if not diff or len(diff) > 2:
        return
    swap = dict(diff)
    for s in later:
        u = urlparse(s["page_url"])
        if u.netloc == a.netloc:
            s["page_url"] = u._replace(path="/".join(swap.get(seg, seg) for seg in u.path.split("/"))).geturl()
    log(f"     ↪ 고른 항목에 맞춰 뒤 화면 주소도 바꿈: {' · '.join(f'{o}→{y}' for o, y in diff)}")


def _same_page(page: Page, want: str) -> bool:
    """지금 화면(또는 그 안 프레임)이 녹화 때 주소와 같은 화면인지 (경로 기준)."""
    return url_path(page.url) == url_path(want) or any(url_path(f.url) == url_path(want) for f in page.frames)


def _follow_link(page: Page, step: dict, prev: dict | None, by_agent: bool, log) -> str:
    """앞 단계에서 링크(a)를 눌렀는데 이 단계의 화면으로 가지 못했으면 녹화 때 주소로 바로 간다.

    화면 구성이 자주 바뀌는 사이트(뉴스·추천 목록)는 위치로 기억한 링크가 다른 링크가 되어 엉뚱한 곳을 누르거나
    아무 변화가 없을 수 있다. 링크는 주소로 가는 것이므로, 같은 사이트 안의 주소면 그 주소로 직접 이동한다.
    """
    want = step.get("page_url") or ""
    if not want or not prev or prev.get("_tied") or step["action"] in ("이동", "대기") or prev.get("action") != "클릭" \
            or (prev.get("locator") or {}).get("tag") != "a":
        return ""
    if _same_page(page, want):
        return ""
    page.wait_for_timeout(1500)   # 화면이 늦게 바뀌는 경우
    if _same_page(page, want):
        return ""
    a, b = urlparse(want), urlparse(page.url)
    if a.scheme not in ("http", "https") or a.netloc != b.netloc:
        return ""
    if safety.check("이동", None, want):
        return ""
    log(f"     ↪ '{prev.get('target', '')}' 링크로 화면이 바뀌지 않아 녹화 때 주소로 바로 이동: {want}")
    page.goto(want, wait_until="domcontentloaded", timeout=30000)
    settle(page)
    return "(앞 링크 대신 녹화 때 주소로 바로 이동) "


def _jump_for_link(page: Page, step: dict, steps: list[dict], log) -> str:
    """링크(a) 클릭 단계에서 그 링크를 못 찾았을 때: 바로 다음 단계가 다른 화면이면 그 화면 주소로 바로 이동한다.
    링크는 주소로 가는 것이라 결과가 같다. 같은 사이트·http(s)·금융 거래 차단 규칙을 지킬 때만."""
    if step.get("action") != "클릭" or (step.get("locator") or {}).get("tag") != "a" or step.get("_tied"):
        return ""   # 값에 따라 고르는 항목이면 녹화 때 주소(다른 항목의 화면)로 가면 안 됨
    later =[s for s in steps if s["step"] > step["step"] and not s.get("skip")]
    want = (later[0].get("page_url") if later else "") or ""
    if not want or later[0]["action"] == "이동" or _same_page(page, want):
        return ""
    a, b = urlparse(want), urlparse(page.url)
    if a.scheme not in ("http", "https") or a.netloc != b.netloc or safety.check("이동", None, want):
        return ""
    log(f"     ↪ '{step.get('target', '')}' 링크를 찾지 못해 다음 화면 주소로 바로 이동: {want}")
    page.goto(want, wait_until="domcontentloaded", timeout=30000)
    settle(page)
    return "(링크를 못 찾아 다음 화면 주소로 바로 이동)"


_CHOOSER_JS = """(nx) => {
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && +s.opacity !== 0; };
  const vw = innerWidth, vh = innerHeight;
  let best = null, bz = -1;
  for (const e of document.querySelectorAll('div,section,dialog,aside,form')) {
    const s = getComputedStyle(e), r = e.getBoundingClientRect();
    const layer = e.tagName === 'DIALOG' ? e.open : (e.getAttribute('role') === 'dialog' || e.getAttribute('aria-modal') === 'true'
                  || ((s.position === 'fixed' || s.position === 'absolute') && (+s.zIndex || 0) >= 100));
    if (!layer || !vis(e) || r.width < 200 || r.height < 120 || (r.width >= vw * 0.98 && r.height >= vh * 0.98)) continue;
    const z = +s.zIndex || 0;
    if (z >= bz) { best = e; bz = z; }
  }
  if (!best) return null;
  const btns = [...best.querySelectorAll('a,button,input[type=button],input[type=submit]')].filter(vis);
  const label = b => (b.innerText || b.value || '').trim();
  const ok = btns.find(b => /^(확인|선택|적용|OK)$/i.test(label(b)));
  if (!ok) return null;
  const text = (best.innerText || '').trim();
  const title = text.split('\\n').map(t => t.trim()).filter(Boolean)[0] || '';
  // 다음 단계가 이 창 안의 것을 누르게 녹화돼 있으면 녹화 때도 있던 창 → 건드리지 않음
  if (nx) {
    if (nx.id && best.querySelector('#' + CSS.escape(nx.id))) return null;
    if (nx.text && btns.some(b => label(b) === nx.text)) return null;
  }
  const rows = [...best.querySelectorAll('tbody tr')].filter(vis).filter(tr => (tr.innerText || '').trim());
  const rowInputs = rows.map(tr => tr.querySelector('input[type=checkbox],input[type=radio]')).filter(Boolean);
  const picked = rowInputs.filter(i => i.checked).length;
  if (!/찾기|선택|검색|조회/.test(title) && !rows.length) return null;   // 안내·공지 창은 대상 아님
  document.querySelectorAll('[data-nyang-ok]').forEach(x => x.removeAttribute('data-nyang-ok'));
  ok.setAttribute('data-nyang-ok', '1');
  let pickRow = false;
  if (rows.length === 1 && !rowInputs.length) {
    const a = rows[0].querySelector('a'); if (a) { a.setAttribute('data-nyang-row', '1'); pickRow = true; }
  }
  return {title: title.slice(0, 40), text: text.slice(0, 2000), rows: rows.length, inputs: rowInputs.length, picked, pickRow};
}"""


def _handle_chooser(page: Page, nxt: dict | None) -> str:
    """녹화 때 없던 선택 창(예: 같은 이름 회사가 여럿이라 뜬 '회사명찾기')이 화면을 가리면:
    이미 골라져 있거나 항목이 하나면 그대로 확인, 고를 것이 여럿인데 정해지지 않았으면 그 이유로 멈춘다."""
    loc = (nxt or {}).get("locator") or {}
    nx = {"id": loc.get("id", ""), "text": (loc.get("text") or (nxt or {}).get("target") or "").strip()}
    try:
        info = page.evaluate(_CHOOSER_JS, nx)
    except Exception:
        return ""
    if not info:
        return ""
    title = info["title"] or "선택"
    if any(w in info["text"] for w in safety.BLOCK_WORDS + ["삭제"]):
        raise StopRun("chooser", f"'{title}' 창 — 거래·삭제 관련 내용이 있어 자동으로 누르지 않음")
    if info["rows"] > 1 and (info["inputs"] == 0 or info["picked"] == 0):
        raise StopRun("chooser", f"'{title}' 창 — 고를 항목 {info['rows']}개")
    if info["pickRow"]:
        page.locator("[data-nyang-row]").first.click(timeout=5000)
        settle(page)
    ok = page.locator("[data-nyang-ok]")
    if ok.count():
        ok.first.click(timeout=5000)
        settle(page)
    page.wait_for_timeout(500)
    try:
        if page.evaluate(_CHOOSER_JS, nx):
            raise StopRun("chooser", f"'{title}' 창이 확인 뒤에도 닫히지 않음")
    except StopRun:
        raise
    except Exception:
        pass
    how = f"항목 {info['picked'] or info['rows']}개 선택된 그대로" if info["rows"] else "그대로"
    return fix_josa(f"↪ 녹화 때 없던 '{title}' 창 → {how} 확인 ")


def _is_checked(el) -> bool | None:
    """체크박스면 지금 체크 상태, 아니면 None."""
    try:
        if el.evaluate("e => e.tagName === 'INPUT' && e.type === 'checkbox'"):
            return el.is_checked()
    except Exception:
        pass
    return None


def _click_at(el, step: dict) -> None:
    """녹화 때 요소 안에서 누른 그 자리를 누른다 (☐ 그림·글자처럼 자리마다 동작이 다른 사이트).
    요소 크기가 달라졌으면 비율로 옮기고, 자리 정보가 없거나 계산이 안 되면 가운데를 누른다."""
    at = step.get("click_at") or {}
    pos = None
    try:
        if at.get("w") and at.get("h"):
            b = el.bounding_box()
            if b and b["width"] > 0 and b["height"] > 0:
                x, y = float(at.get("x", 0)), float(at.get("y", 0))
                if abs(b["width"] - at["w"]) > 2 or abs(b["height"] - at["h"]) > 2:
                    x, y = x * b["width"] / at["w"], y * b["height"] / at["h"]
                x = min(max(x, 1), b["width"] - 1)
                y = min(max(y, 1), b["height"] - 1)
                pos = {"x": x, "y": y}
    except Exception:
        pos = None
    if pos:
        el.click(position=pos)
    else:
        el.click()


def _save_new_downloads(page: Page, tabs: dict, run_dir: Path, result: dict) -> str:
    """아직 저장하지 않은 다운로드를 실행 폴더에 저장 (클릭 뒤 조금 늦게 시작되는 것도 1.5초 기다림)."""
    box = tabs["downloads"]
    done = tabs.setdefault("saved", set())
    for _ in range(6):
        if any(id(d) not in done for d in box):
            break
        try:
            if page.is_closed():
                break
            page.wait_for_timeout(250)
        except Exception:
            break
    msg = ""
    for d in box:
        if id(d) in done:
            continue
        done.add(id(d))
        try:
            name = d.suggested_filename
            if name in result["downloads"]:   # 다운로드 단계에서 이미 저장한 파일
                continue
            d.save_as(str(run_dir / name))
            result["downloads"].append(name)
            msg += f" 다운로드: {name}"
        except Exception:
            continue
    return msg


def _title(pg: Page) -> str:
    try:
        return pg.title()[:40]
    except Exception:
        return ""


def _notify(on_step, page: Page, step: dict | None) -> None:
    """on_step 알림 (화면 읽기 실패는 실행에 영향을 주지 않음)."""
    if not on_step:
        return
    try:
        on_step(page, step)
    except Exception:
        pass


def _run_step(page: Page, step: dict, rec: dict, value: str, n: int, action: str, checks: bool, allow_changes: bool,
              confirm, by_agent: bool, run_dir: Path, result: dict, tables: dict, tabs: dict | None = None,
              nxt: dict | None = None) -> str:
    """단계 하나를 실행해 rec(상태·메시지)를 채운다. 자세한 오류 글을 돌려준다 (없으면 ''). nxt: 다음 단계."""
    detail = ""
    if True:
            try:
                if action == "대기":   # 매크로 고치기에서 넣은 '기다리기' 단계
                    page.wait_for_timeout(int(min(max(float(value or 1), 0), 120) * 1000))
                    rec["message"] = f"{value or 1}초 기다림"
                elif action == "이동":
                    if by_agent and safety.check("이동", None, value or step["page_url"]):
                        raise StopRun("blocked", safety.check("이동", None, value or step["page_url"]))
                    # 화면 구조가 준비되면 진행 (외부 글꼴 등이 느려도 멈추지 않게)
                    page.goto(value or step["page_url"], wait_until="domcontentloaded", timeout=30000)
                elif action in ("스크롤", "수집", "계산"):
                    # 화면을 읽는 단계도 녹화 때와 같은 화면인지 확인 (다른 화면에서 읽으면 0건·엉뚱한 표가 됨)
                    if checks and action != "계산" and step.get("page_url") and not _same_page(page, step["page_url"]):
                        raise StopRun("unexpected_page",
                                      f"현재 {url_path(page.url)}, 예상 {url_path(step['page_url'])}")
                    rec["message"] = _agent_step(page, step, tables, run_dir, result)
                else:
                    # v4: 녹화 때와 같은 페이지에 있는지 확인
                    # (녹화 때 주소가 화면 안 프레임의 주소로 남은 경우도 같은 화면으로 본다)
                    if checks and step.get("page_url") and url_path(page.url) != url_path(step["page_url"]) \
                            and not any(url_path(f.url) == url_path(step["page_url"]) for f in page.frames):
                        raise StopRun("unexpected_page",
                                      f"현재 {url_path(page.url)}, 예상 {url_path(step['page_url'])}")
                    # v4: 데이터 변경 단계는 실행 직전에 확인
                    if checks and step.get("changes_data"):
                        ok = confirm(step) if confirm else allow_changes
                        if not ok:
                            raise StopRun("user_declined", f"{n}단계({step['target']}) 실행 취소")
                    el = None
                    if not (action == "선택" and step["locator"].get("input_type") == "radio"):
                        el, how = find_element(page, step["locator"])
                        if el is None:
                            raise StopRun("element_not_found", step["target"])
                        if how != "id":
                            rec["message"] = f"({how}로 찾음) "
                    if by_agent:   # AI가 만든 매크로는 실행 때도 금융 거래 차단 규칙을 다시 확인
                        why = safety.check("입력" if action in ("입력", "선택") else "클릭", step["locator"], page.url)
                        if why:
                            raise StopRun("blocked", why)
                    if action == "입력":
                        el.fill(value)
                    elif action == "엔터":
                        el.press("Enter")
                    elif action == "선택":
                        _select(page, step, el, value)
                    elif action == "다운로드":
                        # 어느 탭·팝업에서 받든 잡는다 (누르면 팝업이 뜨고 그 안에서 받아지는 사이트도 있음)
                        box = (tabs or {}).get("downloads")
                        if box is None:
                            try:
                                with page.expect_download(timeout=10000) as info:
                                    _click_at(el, step)
                            except Exception:
                                raise StopRun("download_missing", step["target"])
                            dl = info.value
                        else:
                            n0 = len(box)
                            _click_at(el, step)
                            for _ in range(60):   # 최대 15초
                                if len(box) > n0:
                                    break
                                page.wait_for_timeout(250)
                            if len(box) <= n0:
                                raise StopRun("download_missing", step["target"])
                            dl = box[-1]
                        dl.save_as(str(run_dir / dl.suggested_filename))
                        result["downloads"].append(dl.suggested_filename)
                        rec["message"] += f"다운로드: {dl.suggested_filename}"
                    elif action == "제출":
                        el.evaluate("f => (f.form || f).requestSubmit()")
                    elif isinstance(step.get("checked"), bool) and _is_checked(el) == step["checked"]:
                        # 체크박스가 이미 녹화 때 상태 → 누르지 않음 (누르면 반대로 바뀜)
                        rec["message"] += f"이미 {'체크됨' if step['checked'] else '해제됨'} — 그대로 둠"
                    elif by_agent:   # AI가 만든 매크로: 실제 사이트는 덮는 안내창 등이 있어 막히면 다른 방법으로 누름
                        rec["message"] += robust_click(el)
                    else:
                        _click_at(el, step)
                settle(page)
                if step.get("wait_after"):   # 매크로 고치기: 이 단계 뒤 기다릴 시간 (화면이 늦게 뜨는 사이트)
                    page.wait_for_timeout(int(min(max(float(step["wait_after"]), 0), 120) * 1000))
                result["messages"] += [m for m in page_messages(page) if m not in result["messages"]]
                # 녹화 때 없던 선택 창(같은 이름 회사가 여럿 → '회사명찾기' 등)이 떠서 화면을 가리면 처리
                if checks and action in ("클릭", "제출", "엔터"):
                    rec["message"] += _handle_chooser(page, nxt)
                # v4: 조회 결과 0건, 오류 메시지 감지
                if checks and action in ("클릭", "제출", "엔터"):
                    problem = detect_problem(page)
                    if problem:
                        raise StopRun(problem[0], problem[1])
            except StopRun as e:
                rec["status"] = "실패"
                rec["message"] += f"{STOP_REASONS[e.code]} [{e.detail}]"
                rec["reason"] = e.code
            except Exception as e:
                code = error_reason(e)
                rec["status"] = "실패"
                rec["message"] += friendly_error(e) if code == "site_unreachable" else f"{STOP_REASONS[code]} {friendly_error(e)}"
                rec["reason"] = code
                detail = str(e)
    return detail


def _agent_step(page: Page, step: dict, tables: dict, run_dir: Path, result: dict) -> str:
    """AI가 만든 매크로의 단계: 스크롤 · 수집(화면 표 읽기) · 계산(계산 도구 상자). 결과 파일은 다운로드 목록에 넣는다."""
    if step["action"] == "스크롤":
        page.mouse.wheel(0, int(step.get("value") or 2500))
        page.wait_for_timeout(900)
        return ""
    if step["action"] == "수집":
        c = step["collect"]
        rows = None
        for _ in range(10):   # 목록이 늦게 그려지는 화면 대비 (최대 5초)
            rows = collect.read_rows(page, c["selector"], c["kind"], c.get("item", ""), c["columns"], link_column=c.get("link_column", ""))
            if rows:
                break
            page.wait_for_timeout(500)
        if rows is None:
            raise StopRun("element_not_found", f"데이터 목록 '{c['name']}' (화면 구성이 바뀌었을 수 있음)")
        if not rows:
            raise StopRun("no_result", f"'{c['name']}' 목록이 비어 있습니다")
        fname = f"{re.sub(r'[^0-9A-Za-z가-힣_]+', '_', c['name'])}.csv"
        if c.get("append") and c["name"] in tables:   # 여러 페이지 표: 다음 페이지 내용을 이어 붙인다
            have = tables[c["name"]]
            new = [r for r in rows if r not in have]
            tables[c["name"]] = have + new
            collect.save_csv(tables[c["name"]], run_dir / fname)
            return f"{len(new)}행 이어 붙임 (모두 {len(tables[c['name']])}행)"
        tables[c["name"]] = rows
        collect.save_csv(rows, run_dir / fname)
        if fname not in result["downloads"]:
            result["downloads"].append(fname)
        return f"{len(rows)}행 수집"
    c = step["calc"]
    if c["table"] not in tables:
        raise StopRun("action_failed", f"계산할 표 '{c['table']}'가 없습니다 (앞의 수집 단계 실패)")
    try:
        out = calc.run(c["plan"], tables[c["table"]], tables)
    except calc.CalcError as e:
        raise StopRun("structure_mismatch", str(e).splitlines()[0])
    tables[c["as"]] = out
    fname = f"{re.sub(r'[^0-9A-Za-z가-힣_]+', '_', c['as'])}.xlsx"
    calc.save_xlsx(out, run_dir / fname, c["as"])
    result["downloads"].append(fname)
    return f"결과 {len(out)}행" + (" (조건에 맞는 행 없음)" if not out else "")


def describe(macro: dict, values: dict[str, str]) -> str:
    """실행 전 확인용: 변수 값과 단계 목록."""
    lines = [f"매크로: {macro.get('name') or macro['id']}", "", "[변수]"]
    shown = display_values(values)
    for v in macro["variables"]:
        lines.append(f"  {v['name']} = {shown[v['name']]!r}   (규칙: {v['default_rule']}, 녹화값: {v['recorded_value']!r})")
    if not macro["variables"]:
        lines.append("  (없음)")
    lines += ["", "[단계]"]
    for s in macro["steps"]:
        val = render(s.get("value", ""), shown)
        mark = "  ⚠ 데이터 변경" if s.get("changes_data") else ""
        lines.append(f"  {s['step']:>2}. [{s['action']}] {s['description']}"
                     + (f"  → {val!r}" if val and s["action"] in ("입력", "선택") else "") + mark)
    return "\n".join(lines)


def _ask_cli(v: dict) -> str:
    """터미널에서 '직접 입력' 변수 값을 묻는다."""
    prompt = f"{v['name']} ({v.get('description', '')}) 값을 입력하세요: "
    try:
        return getpass.getpass(prompt) if _is_secret(v["name"]) else input(prompt)
    except EOFError:
        raise MacroError(f"'{v['name']}' 값을 입력받을 수 없습니다. --var {v['name']}=값 으로 지정하세요.")


def _confirm_cli(step: dict) -> bool:
    """터미널에서 데이터 변경 단계 실행 여부를 묻는다."""
    try:
        ans = input(f"\n⚠ {step['step']}단계 '{step['description']}'는 데이터를 변경합니다. 실행할까요? (y/n): ")
    except EOFError:
        return False
    return ans.strip().lower() in ("y", "yes", "ㅛ")


def parse_vars(items: list[str]) -> dict[str, str]:
    """['이름=값', ...] → dict."""
    out = {}
    for item in items or []:
        if "=" not in item:
            raise MacroError(f"--var 형식이 잘못되었습니다: {item!r} (예: --var 기준일자=2026-11-20)")
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


def main() -> None:
    """명령줄 실행."""
    parser = argparse.ArgumentParser(description="매크로 실행")
    parser.add_argument("macro", help="매크로 파일 (macros/<id>.json)")
    parser.add_argument("--var", action="append", default=[], help="변수 지정: 이름=값")
    parser.add_argument("--yes", action="store_true", help="실행 전 확인 생략")
    parser.add_argument("--allow-changes", action="store_true", help="데이터 변경 단계를 묻지 않고 실행")
    parser.add_argument("--no-checks", action="store_true", help="v3 방식: 실패 감지 없이 실행")
    parser.add_argument("--headless", action="store_true", help="브라우저 창 없이 실행")
    parser.add_argument("--control", help="실패하면 창을 열어 둔 채 이 파일로 결정(다시 시도·건너뛰기·끝내기)을 기다림")
    parser.add_argument("--resume-from", type=int, help="엑셀 매크로: 이 단계부터 이어서 실행")
    parser.add_argument("--resume-file", help="엑셀 매크로: 이어서 실행할 '_중단' 파일")
    args = parser.parse_args()

    try:
        macro = load_macro(args.macro)
        values = resolve_variables(macro, parse_vars(args.var), ask=_ask_cli)
    except MacroError as e:
        print(f"오류: {e}")
        result = prepare_failure(args.macro, e)
        print(f"RESULT_JSON={Path(result['run_dir']) / 'result.json'}")
        raise SystemExit(2)

    print(describe(macro, values))
    if not args.yes:
        try:
            if input("\n이대로 실행할까요? (y/n): ").strip().lower() not in ("y", "yes", "ㅛ"):
                print("취소했습니다.")
                raise SystemExit(1)
        except EOFError:
            print("확인 입력을 받을 수 없습니다. --yes 옵션을 쓰세요.")
            raise SystemExit(2)

    confirm = None if args.allow_changes or not sys.stdin.isatty() else _confirm_cli
    try:
        result = run_macro(args.macro, values, headless=args.headless, checks=not args.no_checks,
                           allow_changes=args.allow_changes, confirm=confirm,
                           control=Path(args.control) if args.control else None,
                           resume_from=args.resume_from, resume_file=args.resume_file)
    except Exception as e:   # 브라우저·Excel을 켜지 못함 등 단계에 들어가기 전 실패도 결과 화면에 보이게
        print(f"오류: {friendly_error(e) if not isinstance(e, MacroError) else e}")
        result = prepare_failure(args.macro, e)
        print(f"RESULT_JSON={Path(result['run_dir']) / 'result.json'}")
        raise SystemExit(2)
    print(f"RESULT_JSON={Path(result['run_dir']) / 'result.json'}")
    raise SystemExit(0 if result["success"] else 1)


def prepare_failure(macro_path: str | Path, e: Exception, values: dict | None = None) -> dict:
    """실행을 시작하지 못했을 때도 result.json을 남긴다 (몇 단계·원인·해결 방법을 화면에 보여 주려고)."""
    try:
        macro = load_macro(macro_path)
    except Exception:
        macro = {"id": Path(macro_path).stem, "steps": []}
    run_dir = new_run_dir(macro.get("id") or Path(macro_path).stem)
    result = new_result("macro", str(macro_path), run_dir)
    result["kind"] = macro.get("kind", "web")
    result["total"] = len(macro.get("steps", []))
    result["variables"] = display_values(values or {})
    cause = str(e) if isinstance(e, MacroError) else friendly_error(e)
    rec = {"step": 0, "action": "준비", "target": "실행 준비", "value": "", "message": cause}
    result["stop"] = {**stop_info({"description": "실행 준비 (값 확인, 브라우저·Excel 켜기)"}, rec, "prepare_failed",
                                  "" if isinstance(e, MacroError) else str(e)),
                      "hint": "값이 빠졌으면 값을 넣고, 프로그램을 켜지 못했으면 원인을 해결한 뒤 다시 실행하세요."}
    result.update(stopped_at=0, stop_reason="prepare_failed", stop_message=f"실행을 시작하지 못함: {cause}")
    finish_result(result)
    save_result(run_dir, result)
    return result


if __name__ == "__main__":
    main()
