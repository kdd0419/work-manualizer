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
from pathlib import Path
from typing import Callable

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout, sync_playwright

from . import calc, collect, login, safety
from .common import (HUMAN_HANDOFF, STOP_HINTS, STOP_REASONS, VIEWPORT, detect_problem, error_reason, fail_screenshot,
                     find_element, finish_result, friendly_error, new_result, new_run_dir, page_messages,
                     robust_click, save_result, settle, stop_info, url_path)
from .dates import apply_rule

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


def _copy(page: Page, el) -> None:
    """요소 내용을 클립보드에 복사한다. 표(table)는 서식째(칸 합치기 유지), 그 밖은 화면 글자만."""
    # 앞 단계(붙여넣기 등)로 내용이 늦게 바뀌는 화면 대비: 1.5초 동안 그대로일 때까지 (최대 10초) 기다린다
    last, same_since = None, 0.0
    for i in range(40):
        text = el.inner_text()
        if text != last:
            last, same_since = text, i * 0.25
        elif i * 0.25 - same_since >= 1.5:
            break
        page.wait_for_timeout(250)
    el.evaluate("""e => {
        const s = getSelection(); s.removeAllRanges();
        if (e.tagName === 'TABLE') { const r = document.createRange(); r.selectNode(e); s.addRange(r); return; }
        const t = document.createElement('textarea');
        t.id = '__macro_copy'; t.value = e.innerText;
        t.style.position = 'fixed'; t.style.opacity = '0';
        document.body.appendChild(t); t.focus(); t.select();
    }""")
    page.keyboard.press("ControlOrMeta+C")
    page.evaluate("document.getElementById('__macro_copy')?.remove(); getSelection().removeAllRanges()")


def run_macro(macro_path: str | Path, values: dict[str, str], headless: bool = False,
              checks: bool = True, allow_changes: bool = False,
              confirm: Callable[[dict], bool] | None = None,
              log: Callable[[str], None] = print,
              stop_before: int | None = None, on_stop: Callable[[Page], None] | None = None) -> dict:
    """매크로를 실행하고 결과 dict를 돌려준다.

    checks=True(v4): 페이지 확인, 0건·오류 메시지 감지, 데이터 변경 단계 확인
    confirm: 데이터 변경 단계 직전에 호출 (True면 실행). 없으면 allow_changes 값을 따른다.
    stop_before/on_stop: 그 단계 직전에 멈추고 on_stop(page)을 부른다 (웹 화면 구조 읽기용, 말로 고치기 ⑤)
    """
    macro = load_macro(macro_path)
    if macro.get("kind") == "excel":   # 엑셀 매크로는 Excel을 직접 조작하는 실행기로
        from .excel_macro import run_excel_macro
        return run_excel_macro(macro, macro_path, values, render, headless=headless, checks=checks, log=log)
    run_dir = new_run_dir(macro["id"])
    result = new_result("macro", str(macro_path), run_dir)
    result["version"] = "v4" if checks else "v3"
    result["variables"] = display_values(values)
    result["total"] = len(macro["steps"])

    tables: dict[str, list[dict]] = {}   # AI가 만든 매크로의 '수집' 단계가 모은 표
    by_agent = macro.get("source") == "agent"
    with sync_playwright() as p:
        if by_agent:   # AI가 만든 매크로: 사이트별 로그인 기억(브라우저 저장 공간)으로 근무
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
            if any(s["action"] in ("복사", "붙여넣기") for s in macro["steps"]):   # 사이트의 붙여넣기 메뉴가 클립보드를 바로 읽게
                context.grant_permissions(["clipboard-read", "clipboard-write"])
            page = context.new_page()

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
            try:
                if action == "이동":
                    if by_agent and safety.check("이동", None, value or step["page_url"]):
                        raise StopRun("blocked", safety.check("이동", None, value or step["page_url"]))
                    # 화면 구조가 준비되면 진행 (외부 글꼴 등이 느려도 멈추지 않게)
                    target = value or step["page_url"]
                    try:
                        page.goto(target, wait_until="domcontentloaded", timeout=30000)
                    except PlaywrightTimeout:
                        # 로딩 완료 신호가 늦어도 목표 페이지 주소로 바뀌었으면 계속 진행 (느린 사이트 대비)
                        if url_path(page.url) != url_path(target):
                            raise
                        rec["message"] = "(로딩이 늦어 주소만 확인하고 진행) "
                elif action in ("스크롤", "수집", "계산"):
                    rec["message"] = _agent_step(page, step, tables, run_dir, result)
                else:
                    # v4: 녹화 때와 같은 페이지에 있는지 확인
                    if checks and step.get("page_url") and url_path(page.url) != url_path(step["page_url"]):
                        # 화면 안에서 처리하는 로그인 등은 주소가 늦게 바뀌므로 최대 10초 기다린 뒤 판단
                        want = url_path(step["page_url"])
                        try:
                            page.wait_for_url(lambda u: url_path(u) == want, timeout=10000)
                        except PlaywrightTimeout:
                            pass
                    if checks and step.get("page_url") and url_path(page.url) != url_path(step["page_url"]):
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
                    elif action == "우클릭":   # 오른쪽 클릭 (사이트의 오른쪽 클릭 메뉴 열기)
                        el.click(button="right")
                    elif action == "복사":   # 요소 내용을 클립보드로
                        _copy(page, el)
                    elif action == "붙여넣기":   # 클립보드 내용을 칸에 붙여넣기
                        el.click()
                        page.keyboard.press("ControlOrMeta+V")
                    elif action == "선택":
                        _select(page, step, el, value)
                    elif action == "다운로드":
                        try:
                            with page.expect_download(timeout=10000) as info:
                                el.click()
                        except Exception:
                            raise StopRun("download_missing", step["target"])
                        dl = info.value
                        dl.save_as(str(run_dir / dl.suggested_filename))
                        result["downloads"].append(dl.suggested_filename)
                        rec["message"] += f"다운로드: {dl.suggested_filename}"
                    elif action == "제출":
                        el.evaluate("f => (f.form || f).requestSubmit()")
                    elif by_agent:   # AI가 만든 매크로: 실제 사이트는 덮는 안내창 등이 있어 막히면 다른 방법으로 누름
                        rec["message"] += robust_click(el)
                    else:
                        el.click()
                settle(page)
                result["messages"] += [m for m in page_messages(page) if m not in result["messages"]]
                # v4: 조회 결과 0건, 오류 메시지 감지
                if checks and action in ("클릭", "제출"):
                    problem = detect_problem(page)
                    if problem:
                        raise StopRun(problem[0], problem[1])
            except StopRun as e:
                rec["status"] = "실패"
                rec["message"] += f"{STOP_REASONS[e.code]} [{e.detail}]"
                rec["reason"] = e.code
                detail = ""
            except Exception as e:
                code = error_reason(e)
                rec["status"] = "실패"
                rec["message"] += friendly_error(e) if code == "site_unreachable" else f"{STOP_REASONS[code]} {friendly_error(e)}"
                rec["reason"] = code
                detail = str(e)

            if rec["status"] == "실패":
                rec["screenshot"] = fail_screenshot(page, run_dir, n)
                result["stop"] = stop_info(step, rec, rec["reason"], detail)
                result.update(stopped_at=n, stop_reason=rec["reason"],
                              stop_message=f"{n}단계 '{result['stop']['description']}'에서 멈춤: {rec['message']} "
                                           f"→ {STOP_HINTS.get(rec['reason'], HUMAN_HANDOFF)}")
            result["steps"].append(rec)
            log(f"[{n:02d}] {rec['status']:<2} {action:<4} {step['target']} {rec['message']}")
            if rec["status"] == "실패":
                log(f"\n⛔ {n}단계에서 멈췄습니다: {rec['message']}")
                if rec.get("screenshot"):
                    log(f"   화면: {run_dir / rec['screenshot']}")
                log(f"   {HUMAN_HANDOFF}")
                break
        if by_agent:   # 로그인 상태(세션 쿠키 포함)를 다음 근무를 위해 저장
            login.save_state(context, macro.get("start_url") or macro["steps"][0].get("value", ""))
        context.close()
        if browser:
            browser.close()

    finish_result(result)
    save_result(run_dir, result)
    log(f"총 {result['total']}단계 중 {result['succeeded']}단계 성공 → {run_dir / 'result.json'}")
    return result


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
            rows = collect.read_rows(page, c["selector"], c["kind"], c.get("item", ""), c["columns"])
            if rows:
                break
            page.wait_for_timeout(500)
        if rows is None:
            raise StopRun("element_not_found", f"데이터 목록 '{c['name']}' (화면 구성이 바뀌었을 수 있음)")
        if not rows:
            raise StopRun("no_result", f"'{c['name']}' 목록이 비어 있습니다")
        tables[c["name"]] = rows
        fname = f"{re.sub(r'[^0-9A-Za-z가-힣_]+', '_', c['name'])}.csv"
        collect.save_csv(rows, run_dir / fname)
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
                           allow_changes=args.allow_changes, confirm=confirm)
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
