"""로그인 (1-B ④).

A. 로그인 기억: 사이트(도메인)마다 브라우저 저장 공간(profiles/<도메인>/)을 두고, AI 직원이 같은 저장 공간으로 일한다.
   사람이 [로그인 창 열기]로 한 번 로그인하면 그 사이트의 AI 직원 모두가 로그인된 상태로 시작한다.
   (휴대폰·앱 인증, 간편인증, QR 로그인처럼 자동으로 할 수 없는 로그인에 쓴다)
B. 아이디·비밀번호: AI 직원이 요청하면 팀장이 입력한다. 기본은 저장하지 않음(이번 근무에만 쓰고 지움).
   '이 PC에 저장'을 고르면 Windows 자격 증명 관리자에 암호화 저장 (이 PC의 본인 Windows 계정으로만 꺼낼 수 있음).
   비밀번호는 AI에게 보내지 않는다. AI는 '로그인 칸이 어디 있는지'만 고르고, 입력은 코드가 한다.

명령줄: python -m runner.login --url https://사이트   → 보이는 브라우저 창이 열리고, 로그인 후 창을 닫으면 저장됨
"""
import argparse
import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from .common import ROOT, VIEWPORT

PROFILES_DIR = ROOT / "profiles"
CRED_PREFIX = "업무녹화매크로:"


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return re.sub(r"^www\.", "", host)


def profile_dir(url: str) -> Path:
    d = PROFILES_DIR / re.sub(r"[^0-9a-z._-]+", "_", domain_of(url) or "unknown")
    d.mkdir(parents=True, exist_ok=True)
    return d


def has_login_profile(url: str) -> bool:
    d = PROFILES_DIR / re.sub(r"[^0-9a-z._-]+", "_", domain_of(url) or "unknown")
    return (d / ".logged_in").exists()


def needs_profile(macro: dict) -> bool:
    """AI가 만든 웹 업무가 사이트 저장 공간(로그인 기억)을 써야 하는지.
    로그인 단계가 있거나 그 사이트에 로그인 창으로 로그인해 둔 경우만 — 저장 공간은 한 번에 한 근무만 쓸 수 있어 차례를 지킨다.
    공개 화면만 읽는 업무는 따로 브라우저를 열어 같은 사이트라도 동시에 근무할 수 있다."""
    url = macro.get("start_url") or (macro.get("steps") or [{}])[0].get("value", "")
    return any(s.get("login_domain") for s in macro.get("steps") or []) or has_login_profile(url)


# ------------------------------------------------------------------ B. Windows 자격 증명 관리자

def _target(domain: str) -> str:
    return CRED_PREFIX + domain


def get_cred(domain: str) -> tuple[str, str] | None:
    try:
        import win32cred
        c = win32cred.CredRead(_target(domain), win32cred.CRED_TYPE_GENERIC)
        return c["UserName"], c["CredentialBlob"].decode("utf-16-le")
    except Exception:
        return None


def has_cred(domain: str) -> bool:
    return get_cred(domain) is not None


def save_cred(domain: str, user: str, password: str) -> None:
    import win32cred
    win32cred.CredWrite({"Type": win32cred.CRED_TYPE_GENERIC, "TargetName": _target(domain), "UserName": user,
                         "CredentialBlob": password, "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
                         "Comment": "업무 녹화 매크로 AI 직원 로그인"}, 0)


def delete_cred(domain: str) -> bool:
    try:
        import win32cred
        win32cred.CredDelete(_target(domain), win32cred.CRED_TYPE_GENERIC, 0)
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ A. 로그인 상태 저장·복원
# 많은 사이트(특히 사내망)는 브라우저를 닫으면 사라지는 '세션 쿠키'로 로그인을 유지한다.
# 그래서 브라우저 저장 공간만으로는 부족하고, 로그인 상태(쿠키 전체)를 state.json에 따로 저장했다가 다음 근무 때 넣어 준다.

def _state_file(url: str) -> Path:
    return profile_dir(url) / "state.json"


def save_state(ctx, url: str) -> bool:
    """지금 로그인 상태(세션 쿠키 포함)를 저장. 성공하면 True."""
    try:
        st = ctx.storage_state()
        _state_file(url).write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        return True
    except Exception:
        return False


def restore_state(ctx, url: str) -> int:
    """저장해 둔 로그인 상태의 쿠키를 넣는다. 넣은 쿠키 수."""
    f = _state_file(url)
    if not f.exists():
        return 0
    try:
        cookies = json.loads(f.read_text(encoding="utf-8")).get("cookies", [])
        if cookies:
            ctx.add_cookies(cookies)
        return len(cookies)
    except Exception:
        return 0


# ------------------------------------------------------------------ A. 사람이 직접 로그인하는 창

def open_login_window(url: str) -> None:
    """보이는 브라우저 창을 사이트 저장 공간으로 연다. 사람이 로그인하고 창을 닫으면 끝.
    창이 열려 있는 동안 1초마다 로그인 상태를 저장한다 (창을 닫으면 그 뒤로는 읽을 수 없어서)."""
    from playwright.sync_api import sync_playwright
    d = profile_dir(url)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(d), headless=False, viewport=VIEWPORT, locale="ko-KR")
        restore_state(ctx, url)
        closed = {"v": False}
        ctx.on("close", lambda *_: closed.update(v=True))
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        print("로그인 창을 열었습니다. 로그인을 마친 뒤 창을 닫으세요.", flush=True)
        t = time.time()
        while not closed["v"] and time.time() - t < 15 * 60:   # 최대 15분
            if not save_state(ctx, url):
                break
            try:
                if not ctx.pages:   # 사람이 탭을 모두 닫음
                    break
                ctx.pages[0].wait_for_timeout(1000)
            except Exception:
                break
        try:
            ctx.close()
        except Exception:
            pass
    (d / ".logged_in").write_text(domain_of(url), encoding="utf-8")
    print(f"LOGIN_DONE={domain_of(url)}")


def main() -> None:
    ap = argparse.ArgumentParser(description="사이트 로그인 창 열기 (로그인 기억)")
    ap.add_argument("--url", required=True)
    open_login_window(ap.parse_args().url)


if __name__ == "__main__":
    main()
