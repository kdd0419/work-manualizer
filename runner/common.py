"""재생(v1)과 매크로 실행(v3+)이 함께 쓰는 도구: 요소 찾기, 실패 감지, 결과 저장."""
import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Locator, Page

ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = ROOT / "runs"
VIEWPORT = {"width": 1280, "height": 800}
FIND_TIMEOUT_MS = 5000

# 실행을 멈추는 원인 코드 → 사람이 읽는 설명
STOP_REASONS = {
    "element_not_found": "화면에서 대상 요소를 찾지 못했습니다. 화면 구성이 바뀌었거나 이전 단계가 실패했을 수 있습니다.",
    "unexpected_page": "예상과 다른 페이지로 이동했습니다. 로그인 만료나 오류 페이지일 수 있습니다.",
    "no_result": "조회 결과가 0건입니다. 조회 조건(날짜·구분)이 맞는지 확인하세요.",
    "error_message": "화면에 오류 메시지가 표시되었습니다.",
    "download_missing": "다운로드가 일어나지 않았습니다.",
    "user_declined": "사용자가 실행을 취소했습니다.",
    "action_failed": "동작 실행 중 오류가 났습니다.",
    "file_missing": "작업할 파일을 찾지 못했습니다. 파일 경로를 확인하세요.",
    "structure_mismatch": "엑셀 파일 형식(시트·머리글)이 녹화 때와 다릅니다. 같은 양식의 파일인지 확인하세요.",
    "excel_not_found": "엑셀 파일에서 대상(시트·열·행)을 찾지 못했습니다.",
    "formula_error": "수식 결과에 오류(#DIV/0!, #VALUE! 등)가 생겼습니다.",
    "blocked": "금융 거래·계정 보호 규칙 때문에 AI가 실행할 수 없는 동작입니다.",
    "prepare_failed": "실행을 시작하지 못했습니다.",
    "site_unreachable": "사이트에 접속하지 못했습니다.",
    "window_missing": "실행할 프로그램 창을 찾지 못했습니다.",
    "unsupported": "자동 실행을 지원하지 않는 동작입니다.",
    "chooser": "녹화 때 없던 선택 창이 떠서 무엇을 고를지 정할 수 없습니다.",
}
HUMAN_HANDOFF = "자동 실행을 멈췄습니다. 이 단계부터는 사람이 직접 처리하세요."

# 멈춘 이유별 '이렇게 해 보세요' (실행 결과 화면·AI 직원 보고에 함께 보여 줌)
STOP_HINTS = {
    "element_not_found": "멈춘 화면 사진에서 그 버튼·입력 칸이 보이는지 확인하세요. 화면이 늦게 뜬 것이면 [같은 단계 다시 시도]를, "
                         "이름이 바뀌었으면 ④ 매크로 실행의 '✏️ 매크로 고치기 → 찾는 방법'에서 보이는 글자를 고치세요.",
    "unexpected_page": "로그인이 풀렸거나 앞 단계 뒤에 다른 화면(안내·오류)이 떴을 수 있습니다. 직접 로그인해 본 뒤 다시 실행하세요.",
    "no_result": "같은 조건(날짜·구분)으로 직접 조회해 보세요. 정말 0건이면 오늘은 처리할 것이 없는 정상 상황일 수 있습니다.",
    "error_message": "멈춘 화면의 오류 문구를 읽고, 입력한 값(날짜·번호 등)이 맞는지 확인하세요.",
    "download_missing": "다운로드 버튼을 직접 눌러 파일이 받아지는지, 브라우저·보안 프로그램이 다운로드를 막는지 확인하세요.",
    "user_declined": "데이터를 바꾸는 단계라 실행하지 않았습니다. 실행하려면 '데이터 변경 단계도 실행'을 켜고 다시 실행하세요.",
    "action_failed": "화면이 늦게 뜨면 다시 실행하면 될 때가 많습니다. 계속 같은 곳에서 멈추면 아래 '자세한 오류'를 전산 담당자에게 보여 주세요.",
    "file_missing": "고른 파일이 실제로 있는지, 다른 프로그램(Excel)에서 열려 있지 않은지 확인하세요.",
    "structure_mismatch": "녹화 때와 같은 양식(시트 이름·머리글 순서)의 파일인지 확인하세요. 양식이 바뀌었으면 새 파일로 다시 녹화하세요.",
    "excel_not_found": "파일에 그 시트·열·행이 있는지 확인하세요. 파일을 고친 뒤 [이어서 실행]으로 멈춘 단계부터 다시 할 수 있습니다.",
    "formula_error": "결과 파일(_중단.xlsx)에서 오류 칸을 열어 원인(빈 칸, 0으로 나누기 등)을 확인하세요.",
    "blocked": "안전 규칙으로 막은 동작입니다. 이 단계는 사람이 직접 처리하세요.",
    "prepare_failed": "아래 원인을 확인한 뒤 다시 실행하세요.",
    "site_unreachable": "주소가 맞는지, 이 PC의 브라우저로 그 주소가 직접 열리는지, 사내망(VPN)·인터넷 연결을 확인한 뒤 다시 실행하세요.",
    "window_missing": "그 프로그램을 켜고 녹화 때와 같은 화면(창 제목)을 연 뒤 다시 실행하세요. 대화상자 단계라면 앞 단계에서 그 창이 떴는지 확인하세요.",
    "unsupported": "이 단계(끌기 등)는 사람이 직접 하세요. 매크로 고치기에서 이 단계를 건너뛰기로 둘 수 있습니다.",
    "chooser": "같은 이름이 여러 개라 사이트가 고르라고 묻는 경우가 많습니다. 멈춘 화면에서 직접 고른 뒤 [건너뛰기]로 이어 가거나, "
               "입력 값을 더 정확하게(종목코드 등) 바꿔 다시 실행하세요.",
}

# 자동 실행 도구가 내는 영어 오류 → 한국어 설명 (먼저 맞는 것)
_ERROR_KO = [
    (r"Executable doesn't exist|browserType\.launch: .*not found", "자동 실행용 브라우저(Chromium)를 찾지 못했습니다. setup.bat을 다시 실행하세요."),
    (r"spawn .*(EPERM|EACCES)|Access is denied|액세스가 거부", "보안 프로그램이나 권한 설정이 자동 실행 프로그램을 막았습니다. 보안 담당자에게 허용을 요청하세요."),
    (r"ERR_NAME_NOT_RESOLVED", "사이트 주소를 찾지 못했습니다. 주소와 사내망(VPN) 연결을 확인하세요."),
    (r"ERR_INTERNET_DISCONNECTED", "인터넷(사내망) 연결이 끊겼습니다."),
    (r"ERR_CONNECTION_(REFUSED|RESET|TIMED_OUT|CLOSED)|ERR_ADDRESS_UNREACHABLE", "사이트에 연결하지 못했습니다. 사이트가 꺼져 있거나 사내망 연결이 끊겼을 수 있습니다."),
    (r"ERR_PROXY|ERR_TUNNEL", "프록시(사내 인터넷 경유 서버) 연결에 실패했습니다."),
    (r"ERR_CERT|SSL", "사이트 보안 인증서 오류입니다. 이 PC에 회사 인증서가 설치되어 있는지 확인하세요."),
    (r"intercepts pointer events", "다른 창·안내문(팝업)이 누를 곳을 가리고 있었습니다."),
    (r"strict mode violation", "같은 이름의 대상이 화면에 여러 개 있어 어느 것을 눌러야 할지 정하지 못했습니다."),
    (r"not visible|element is outside of the viewport", "대상이 화면에 보이지 않는 상태였습니다 (접혀 있거나 아직 안 뜸)."),
    (r"not enabled|disabled", "대상이 눌리지 않는 상태(비활성)였습니다. 앞 단계 입력이 빠졌을 수 있습니다."),
    (r"has been closed|Target closed|Browser closed", "자동 실행 창이 도중에 닫혔습니다 (직접 닫았거나 보안 프로그램이 닫음)."),
    (r"Timeout .*exceeded|timed out|TimeoutError", "화면이 제때 응답하지 않았습니다 (시간 초과). 사이트가 느리거나 화면이 바뀌었을 수 있습니다."),
    (r"Invalid class string|CoInitialize|com_error|-2147221005", "Excel을 실행하지 못했습니다. Excel 설치와 회사 정책(자동화 허용)을 확인하세요."),
]


def friendly_error(e: Exception | str) -> str:
    """오류를 사람이 읽을 수 있는 한국어 한 줄로. 모르는 오류는 첫 줄을 그대로 (짧게)."""
    text = str(e)
    for pat, ko in _ERROR_KO:
        if re.search(pat, text, re.I):
            return ko
    m = re.search(r"net::(ERR_[A-Z_]+)", text)
    if m:   # 그 밖의 브라우저 접속 오류
        return f"사이트에 접속하지 못했습니다 (오류 코드 {m.group(1)})."
    first = (text.strip().splitlines() or [type(e).__name__ if isinstance(e, Exception) else ""])[0]
    return re.sub(r"^\w+\.\w+: ", "", first)[:200]   # 'Page.goto: ' 같은 도구 이름은 뺌


def error_reason(e: Exception) -> str:
    """오류 종류 → 멈춘 이유 키 (접속 문제는 따로 안내)."""
    return "site_unreachable" if re.search(r"net::ERR_|ERR_NAME_NOT_RESOLVED", str(e)) else "action_failed"


def stop_info(step_def: dict | None, rec: dict, reason: str, detail: str = "") -> dict:
    """멈춘 곳 요약: 몇 단계, 무엇을 하던 중, 원인, 해결 방법, 자세한 오류(전산 담당자용)."""
    s = step_def or {}
    return {"step": rec.get("step", 0), "description": s.get("description") or rec.get("target", ""),
            "action": rec.get("action", ""), "target": rec.get("target", ""), "value": rec.get("value", ""),
            "reason": reason, "cause": rec.get("message", "").strip() or STOP_REASONS.get(reason, ""),
            "hint": STOP_HINTS.get(reason, ""), "detail": detail[:1500], "screenshot": rec.get("screenshot", "")}


DECIDE_TIMEOUT = 30 * 60   # 실패 뒤 사람의 결정을 기다리는 최대 시간 (지나면 끝내기)


def wait_decision(control: Path, run_dir: Path, stop: dict, log) -> str:
    """실패한 단계에서 멈춘 채로 사람의 결정을 기다린다: 'retry'(같은 단계 다시) · 'skip'(건너뛰고 계속) · 'stop'(끝내기).

    관리 화면은 PAUSED= 줄로 멈춘 곳을 알고, 결정은 control 파일({"decision": …})로 보낸다.
    브라우저·프로그램 창은 열어 둔 채라, 사람이 그 화면에서 문제(팝업·로그인 등)를 직접 해결한 뒤 다시 시도할 수 있다.
    """
    control = Path(control)
    try:
        control.write_text(json.dumps({"decision": ""}), encoding="utf-8")
    except Exception:
        return "stop"
    log(f"⏸ {stop.get('step')}단계에서 멈췄습니다 — 창은 열어 둔 채 기다립니다. 관리 화면에서 [다시 시도]·[건너뛰고 계속]·[끝내기]를 고르세요.")
    print("PAUSED=" + json.dumps({**stop, "run_dir": Path(run_dir).name}, ensure_ascii=False), flush=True)
    end = time.time() + DECIDE_TIMEOUT
    decision = "stop"
    while time.time() < end:
        try:
            d = json.loads(control.read_text(encoding="utf-8")).get("decision", "")
        except Exception:
            d = ""
        if d in ("retry", "skip", "stop"):
            decision = d
            break
        time.sleep(0.5)
    else:
        log("결정을 30분 동안 받지 못해 실행을 끝냅니다.")
    try:
        control.write_text(json.dumps({"decision": ""}), encoding="utf-8")
    except Exception:
        pass
    print("RESUMED=" + decision, flush=True)
    return decision


def url_path(url: str) -> str:
    """URL에서 경로만 뽑는다 (예: http://x/a?b=1 → /a)."""
    return urlparse(url).path or "/"


def new_run_dir(source_id: str) -> Path:
    """runs/<원본id>_<타임스탬프>/ 폴더를 만든다."""
    d = RUNS_DIR / f"{source_id}_{datetime.now():%Y%m%d_%H%M%S}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _unique(loc: Locator) -> Locator | None:
    """정확히 하나만 보이면 그 요소를 돌려준다."""
    try:
        if loc.count() == 1:
            return loc.first
        visible = [loc.nth(i) for i in range(loc.count()) if loc.nth(i).is_visible()]
        return visible[0] if len(visible) == 1 else None
    except Exception:
        return None


def find_element(page: Page, locator: dict, strategies=("id", "label", "text", "selector"),
                 timeout_ms: int = FIND_TIMEOUT_MS) -> tuple[Locator | None, str]:
    """요소를 id → label 텍스트 → 버튼 텍스트 → CSS 선택자 순으로 찾는다.

    돌려주는 값: (찾은 요소, 사용한 방법). 못 찾으면 (None, "").
    """
    tag = locator.get("tag", "")
    input_type = locator.get("input_type", "")
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        for scope, where in _scopes(page, locator.get("frame", "")):
            for s in strategies:
                loc = None
                if s == "text" and locator.get("text_value"):
                    # 변수 값에 따라 달라지는 항목(자동완성 목록 등): 이번 실행 값이 들어 있는 항목 (그 값으로 시작하는 것 먼저)
                    v = locator["text_value"]
                    base = scope.locator(tag or "a, button, li, [role=option]")
                    for pat in (rf"^\s*{re.escape(v)}(\s|$)", rf"^\s*{re.escape(v)}", re.escape(v)):
                        try:
                            cand = base.filter(has_text=re.compile(pat))
                            for i in range(min(cand.count(), 20)):
                                if cand.nth(i).is_visible():
                                    return cand.nth(i), "text(이번 값)" + where
                        except Exception:
                            break
                    continue
                if s == "id" and locator.get("id"):
                    loc = scope.locator(f'[id="{locator["id"]}"]')
                elif s == "label" and locator.get("label") and tag in ("input", "select", "textarea", ""):
                    loc = scope.get_by_label(locator["label"], exact=True)
                    if input_type in ("radio", "checkbox") and locator.get("name"):
                        loc = loc.and_(scope.locator(f'[name="{locator["name"]}"]'))
                elif s == "text" and locator.get("text"):
                    if tag in ("button", "a", "input"):
                        role = "link" if tag == "a" else "button"
                        loc = scope.get_by_role(role, name=locator["text"], exact=True)
                    elif tag:   # 버튼이 아닌 메뉴(div·li·td·span): 그 종류 요소 중 글자(첫 줄)가 같은 것
                        loc = scope.locator(tag).filter(has_text=re.compile(rf"^\s*{re.escape(locator['text'])}(\s|$)"))
                    else:       # 매크로 고치기에서 직접 추가한 단계: 보이는 글자로
                        loc = scope.get_by_text(locator["text"], exact=True)
                elif s == "selector" and locator.get("selector"):
                    loc = scope.locator(locator["selector"])
                if loc is not None:
                    found = _unique(loc)
                    if found is not None:
                        return found, s + where
        if time.monotonic() > deadline:
            return None, ""
        page.wait_for_timeout(200)


def _scopes(page: Page, frame: str):
    """요소를 찾을 곳: 녹화 때 프레임(iframe) 안이었으면 그 프레임 먼저, 그다음 본 화면과 나머지 프레임.

    회사 인트라넷은 메뉴·본문을 프레임으로 나눈 화면이 많아, 본 화면에서만 찾으면 못 찾는다.
    """
    frames = [f for f in page.frames if f != page.main_frame]
    named = [f for f in frames if frame and (f.name == frame or _frame_id(f) == frame)]
    out = [(f, f" · 프레임 '{frame}'") for f in named] + [(page, "")]
    out += [(f, " · 프레임") for f in frames if f not in named]
    return out


def _frame_id(f) -> str:
    try:
        el = f.frame_element()
        return el.get_attribute("id") or el.get_attribute("name") or ""
    except Exception:
        return ""


def robust_click(loc: Locator) -> str:
    """보통 클릭 → (다른 요소가 덮고 있거나 움직이는 화면이면) 강제 클릭 → 페이지 안에서 누르기. 쓴 방법을 돌려준다."""
    try:
        loc.click(timeout=4000)
        return ""
    except Exception:
        pass
    try:
        loc.click(timeout=3000, force=True)
        return "(강제 클릭)"
    except Exception:
        pass
    loc.evaluate("e => e.click()")
    return "(페이지 안에서 누름)"


def settle(page: Page) -> None:
    """동작 후 페이지 이동·로딩이 끝날 때까지 잠깐 기다린다.

    화면 구조(DOM)가 준비될 때까지는 기다리고, 글꼴 같은 외부 파일까지 다 받는 'load'는 짧게만 기다린다.
    (인터넷이 느릴 때 외부 글꼴 때문에 30초씩 멈추던 문제 방지)
    """
    try:
        page.wait_for_load_state("domcontentloaded", timeout=10000)
        page.wait_for_load_state("load", timeout=3000)
    except Exception:
        pass
    page.wait_for_timeout(150)


def visible_text(page: Page, selector: str) -> str:
    """선택자에 해당하는 요소가 보이면 그 텍스트, 아니면 빈 문자열."""
    try:
        loc = page.locator(selector)
        if loc.count() and loc.first.is_visible():
            # 알림 앞의 아이콘 글자(✓, !)는 빼고 문구만
            return re.sub(r"^[✓!\s]+", "", loc.first.inner_text()).strip()
    except Exception:
        pass
    return ""


def detect_problem(page: Page) -> tuple[str, str] | None:
    """화면에 '결과 없음'이나 오류 메시지가 보이면 (원인 코드, 화면 문구)를 돌려준다."""
    msg = visible_text(page, "#error-message, .alert-error")
    if msg:
        return "error_message", msg
    msg = visible_text(page, "#no-result")
    if msg:
        return "no_result", msg
    try:
        body = page.inner_text("body")
    except Exception:
        return None
    if re.search(r"조회 결과가 없습니다|조회 결과 0건", body):
        return "no_result", "조회 결과가 없습니다"
    return None


def page_messages(page: Page) -> list[str]:
    """저장 완료 같은 안내 메시지를 모은다."""
    msg = visible_text(page, "#save-message, .alert-success")
    return [msg] if msg else []


def fail_screenshot(page: Page, run_dir: Path, step_no: int) -> str:
    """실패한 화면을 저장하고 상대 경로를 돌려준다."""
    rel = f"fail_step{step_no:03d}.jpg"
    try:
        page.screenshot(path=str(run_dir / rel), type="jpeg", quality=70, full_page=True)
        return rel
    except Exception:
        return ""


def save_result(run_dir: Path, result: dict) -> Path:
    """result.json으로 저장한다 (평가 스크립트가 읽는 형식)."""
    path = run_dir / "result.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def new_result(mode: str, source: str, run_dir: Path) -> dict:
    """결과 기본 틀. replay와 macro가 같은 형식을 쓴다."""
    return {
        "mode": mode,                  # "replay"(v1) / "macro"(v3, v4)
        "source": source,              # 녹화 폴더 또는 매크로 파일
        "run_dir": str(run_dir),
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "finished_at": None,
        "variables": {},
        "total": 0,
        "succeeded": 0,
        "success": False,
        "stopped_at": None,            # 멈춘 단계 번호
        "stop_reason": None,           # STOP_REASONS의 키
        "stop_message": None,
        "steps": [],                   # [{step, action, target, status, message, ...}]
        "downloads": [],               # 다운로드된 파일명
        "messages": [],                # 저장 완료 등 화면 메시지
    }


def finish_result(result: dict) -> dict:
    """성공 수와 종료 시각을 채운다."""
    result["succeeded"] = sum(1 for s in result["steps"] if s["status"] in ("성공", "건너뜀"))
    result["success"] = result["stopped_at"] is None and result["succeeded"] == result["total"]
    result["finished_at"] = datetime.now().isoformat(timespec="seconds")
    return result
