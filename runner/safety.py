"""AI 직원이 직접 화면을 조작할 때의 안전 규칙 (1-B).

금융 거래·돈이 움직이는 동작, 계정을 없애는 동작은 AI가 절대 누르거나 제출하지 못한다.
체크박스·결재 설정과 관계없이 항상 적용된다 (AI가 판단을 바꿔도 코드가 막음).
조회용 화면(예: '주문 내역' 링크)도 이름이 비슷하면 막힐 수 있다 — 안전을 우선한다.
"""
import re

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


def check(action: str, element: dict | None, page_url: str = "") -> str | None:
    """막아야 하면 이유(문장), 괜찮으면 None.

    action: '클릭' '입력' '선택' '제출' '이동' 등
    element: {"text","aria","title","value","id","name","role","href"} 중 아는 것
    """
    if action == "이동":
        return None if not BLOCK_URL.search(page_url or "") else f"거래·결제 화면으로 이동은 막혀 있습니다 ({page_url})"
    if BLOCK_URL.search(page_url or "") and action in ("클릭", "입력", "선택", "제출"):
        return f"거래·결제 화면({page_url})에서는 AI가 조작할 수 없습니다"
    el = element or {}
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
        m = _EN.search(re.sub(r"[_\-]", " ", v))
        if m or BLOCK_URL.search(v):
            return f"요소({k}={v[:40]})가 거래·결제 기능으로 보여 AI가 누를 수 없습니다"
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
    print("안전 규칙 자체 확인 통과")


if __name__ == "__main__":
    _selftest()
