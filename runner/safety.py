"""AI 직원이 직접 화면을 조작할 때의 안전 규칙 (1-B).

금융 거래·돈이 움직이는 동작, 계정을 없애는 동작은 AI가 절대 누르거나 제출하지 못한다.
체크박스·결재 설정과 관계없이 항상 적용된다 (AI가 판단을 바꿔도 코드가 막음).
조회용 화면(예: '주문 내역' 링크)도 이름이 비슷하면 막힐 수 있다 — 안전을 우선한다.

사이트별 '조회 화면 허용' (팀장이 직접 켬, profiles/view_pages.json — 이 PC에만, 커밋·배포하지 않음):
  종목 상세처럼 주소에 order가 들어가도 조회용인 화면에 한해, 그 화면으로 가기와 링크·탭 누르기만 허용한다.
  그 화면에서도 거래 단추(매수·주문하기 등), 값 입력·선택·제출, 진행 단추(확인·다음·완료·동의 등)는 계속 막는다.
"""
import json
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

VIEW_FILE = Path(__file__).resolve().parent.parent / "profiles" / "view_pages.json"
# 조회 허용 화면에서도 막는 진행 단추 (주문서를 넘기거나 확정하는 말)
PROGRESS_WORDS = ["확인", "다음", "완료", "동의", "진행", "계속", "신청", "제출", "확정", "실행", "예약"]

# 글자 안에 들어 있기만 해도 막는 말
BLOCK_WORDS = [
    "매수", "매도", "주문", "구매", "판매", "결제", "이체", "송금", "출금", "환전", "대출", "청약",
    "충전", "입금하기", "카드등록", "자동이체", "탈퇴", "해지", "계좌해지", "약정",
]
# 버튼 글자가 정확히 이것일 때만 막는 짧은 말 (다른 뜻으로도 쓰여서)
BLOCK_EXACT = ["사기", "팔기", "사고팔기", "살게요", "팔게요", "구매하기", "판매하기"]
# 영어 (단어 단위)
BLOCK_EN = ["buy", "sell", "order", "purchase", "checkout", "pay", "payment", "transfer", "withdraw", "trade", "deposit"]
# 주소에 들어 있으면 그 화면에서의 클릭·입력·제출을 막는다
BLOCK_URL = re.compile(r"/(order|orders|trade|trading|checkout|payment|pay|transfer|withdraw)(/|$|\?)", re.I)

_EN = re.compile(r"\b(" + "|".join(BLOCK_EN) + r")\b", re.I)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def _domain(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def view_allowed() -> list[str]:
    """조회 화면을 허용한 사이트(도메인) 목록."""
    try:
        return [str(d) for d in json.loads(VIEW_FILE.read_text(encoding="utf-8")).get("domains", [])]
    except Exception:
        return []


def set_view_allowed(domain: str, on: bool) -> list[str]:
    """사이트의 조회 화면 허용을 켜거나 끈다 (팀장이 화면에서 직접)."""
    d = _domain(domain if "//" in domain else "https://" + domain)
    if not d:
        raise ValueError("사이트 주소가 올바르지 않습니다")
    cur = [x for x in view_allowed() if x != d] + ([d] if on else [])
    VIEW_FILE.parent.mkdir(parents=True, exist_ok=True)
    VIEW_FILE.write_text(json.dumps({"domains": cur}, ensure_ascii=False, indent=1), encoding="utf-8")
    return cur


def _is_view_ok(url: str) -> bool:
    return bool(url) and _domain(url) in view_allowed()


def check(action: str, element: dict | None, page_url: str = "") -> str | None:
    """막아야 하면 이유(문장), 괜찮으면 None.

    action: '클릭' '입력' '선택' '제출' '이동' 등
    element: {"text","aria","title","value","id","name","role","href","tag"} 중 아는 것
    """
    if action == "이동":
        if not BLOCK_URL.search(page_url or "") or _is_view_ok(page_url):
            return None
        return f"거래·결제 화면으로 보이는 주소({page_url})로 이동은 막혀 있습니다"
    el = element or {}
    view_page = BLOCK_URL.search(page_url or "") and _is_view_ok(page_url)   # 팀장이 조회용으로 허용한 거래 주소 화면
    if BLOCK_URL.search(page_url or "") and not view_page and action in ("클릭", "입력", "선택", "제출"):
        return f"거래·결제 화면으로 보이는 주소({page_url})에서는 AI가 조작할 수 없습니다"
    if view_page:
        if action in ("입력", "선택", "제출"):
            return f"조회용으로 허용한 화면이지만 주문 화면({page_url})이라 값 입력·선택·제출은 막혀 있습니다"
        for t in (el.get(k) for k in ("text", "aria", "title", "value") if el.get(k)):
            hit = next((w for w in PROGRESS_WORDS if w in _norm(t)), None)
            if hit:
                return f"조회용으로 허용한 화면이지만 '{str(t)[:30]}'은(는) 주문을 진행하는 단추일 수 있어 막혀 있습니다"
    texts = [el.get(k) for k in ("text", "aria", "title", "value") if el.get(k)]
    for t in texts:
        n = _norm(t)
        if n in BLOCK_EXACT:
            return f"'{t}' 버튼은 금융 거래 동작이라 AI가 누를 수 없습니다"
        hit = next((w for w in BLOCK_WORDS if w in n), None)
        if hit:
            return f"'{str(t)[:30]}'에 '{hit}'이(가) 들어 있어 AI가 누를 수 없습니다 (금융 거래·계정 보호 규칙)"
        m = _EN.search(str(t))
        if m:
            return f"'{str(t)[:30]}'에 '{m.group(1)}'이(가) 들어 있어 AI가 누를 수 없습니다 (금융 거래 보호 규칙)"
    for k in ("id", "name", "href"):
        v = str(el.get(k) or "")
        if k == "href" and v and (el.get("tag") in ("a", None, "")) and _is_view_ok(urljoin(page_url or "", v)):
            continue   # 조회용으로 허용한 사이트의 링크: 그 화면으로 가기만 함 (거래 단추는 위 글자 검사에서 막힘)
        m = _EN.search(re.sub(r"[_\-]", " ", v))
        if m or BLOCK_URL.search(v):
            return (f"누르려던 요소의 {k}({v[:60]})에 거래·결제를 뜻하는 말이 있어 막았습니다"
                    + (" — 조회용 화면이면 이 사이트의 '조회 화면 허용'을 켜세요" if k == "href" else ""))
    return None


def _selftest() -> None:
    must_block = [("클릭", {"text": "매수"}), ("클릭", {"text": "구매하기"}), ("클릭", {"text": " 팔기 "}),
                  ("클릭", {"aria": "주문하기"}), ("제출", {"text": "송금"}), ("클릭", {"text": "Buy now"}),
                  ("클릭", {"id": "btn-order"}), ("클릭", {"href": "/checkout"}), ("입력", {}, "https://x.com/trade/AAPL"),
                  ("클릭", {"text": "회원 탈퇴"}), ("이동", {}, "https://x.com/order?id=1")]
    must_pass = [("클릭", {"text": "처리 현황"}), ("클릭", {"text": "문서 검색"}), ("클릭", {"text": "1개월"}),
                 ("클릭", {"text": "사기 피해 예방 안내"}), ("이동", {}, "https://x.com/stocks/ranking"),
                 ("클릭", {"text": "다음 페이지"}), ("입력", {"name": "keyword"})]
    for a, el, *u in must_block:
        assert check(a, el, u[0] if u else ""), (a, el, u)
    for a, el, *u in must_pass:
        assert check(a, el, u[0] if u else "") is None, (a, el, u, check(a, el, u[0] if u else ""))
    print("예:", check("클릭", {"text": "매수"}))
    # 조회 화면 허용 (임시 파일로 시험)
    global VIEW_FILE
    import tempfile
    real, VIEW_FILE = VIEW_FILE, Path(tempfile.mkdtemp()) / "view_pages.json"
    try:
        pg = "https://shop.example.com/stocks/A1/order"
        assert check("클릭", {"tag": "a", "href": "/stocks/A1/order"}, "https://shop.example.com/stocks/A1")
        assert check("이동", {}, pg)
        set_view_allowed("https://www.shop.example.com/x", True)
        assert view_allowed() == ["shop.example.com"]
        assert check("클릭", {"tag": "a", "href": "/stocks/A1/order"}, "https://shop.example.com/stocks/A1") is None
        assert check("이동", {}, pg) is None
        assert check("클릭", {"text": "시세"}, pg) is None
        for a, el in [("클릭", {"text": "매수"}), ("클릭", {"text": "주문하기"}), ("클릭", {"text": "확인"}),
                      ("클릭", {"text": "다음"}), ("입력", {"name": "qty"}), ("선택", {"text": "시장가"}),
                      ("클릭", {"tag": "button", "id": "btn-buy"})]:
            assert check(a, el, pg), (a, el)
        assert check("클릭", {"tag": "a", "href": "https://other.com/order"}, pg)   # 다른 사이트는 여전히 막음
        set_view_allowed("shop.example.com", False)
        assert check("이동", {}, pg)
    finally:
        VIEW_FILE = real
    print("안전 규칙 자체 확인 통과")


if __name__ == "__main__":
    _selftest()
