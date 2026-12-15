"""개인정보 가리기 (→ docs/decisions/012).

두 겹으로 가린다.
  B. 녹화할 때: 사진을 찍는 순간 개인정보 칸·글자 위치를 찾아 검은 상자로 칠해 저장한다.
     원본 사진에도 남지 않고, 해석할 때 외부 AI로 보내는 사진에도 나가지 않는다.
     - 웹: 화면 구조(DOM)에서 개인정보 입력 칸, 주민·전화·이메일·카드·계좌 모양 글자, '고객명·연락처' 같은 표 열
     - 창: 접근성(UI Automation)으로 읽히는 개인정보 입력 칸과 그런 모양의 글자
  A. 반출(PDF)할 때: 원본은 내 PC에 그대로 두고, 내보내는 PDF에만
     - 글: 개인정보 칸에 입력한 값과 개인정보 모양 글자를 '홍*동', '010-****-5678'처럼 바꾼다
     - 사진: 사용자가 '가리기 확인' 화면에서 칠한 상자를 검게 덮는다 (recordings/<id>/privacy.json)
자동 감지는 놓칠 수 있으므로 반출 전 사람이 마지막으로 확인한다.
"""
from __future__ import annotations

import io
import json
import re
import time
from pathlib import Path

# ------------------------------------------------------------------ 개인정보 모양 (JS에서도 같은 식을 쓴다)

PATTERNS = [   # (종류, 정규식) — 앞뒤가 숫자가 아닐 때만
    ("주민등록번호", r"(?<!\d)\d{6}\s?-\s?[1-8]\d{6}(?!\d)"),
    ("카드번호", r"(?<!\d)\d{4}[- ]\d{4}[- ]\d{4}[- ]\d{4}(?!\d)"),
    ("휴대전화", r"(?<!\d)01[016789][-. ]?\d{3,4}[-. ]?\d{4}(?!\d)"),
    ("전화번호", r"(?<!\d)0(?:2|[3-6][1-5]|70)[-. )]\s?\d{3,4}[-. ]\d{4}(?!\d)"),
    ("이메일", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"),
    ("계좌번호", r"(?<!\d)\d{2,6}-\d{2,6}-\d{2,8}(?:-\d{1,3})?(?!\d)"),
]
_RX = [(k, re.compile(p)) for k, p in PATTERNS]

# 개인정보 칸으로 볼 이름 (칸 이름·id·라벨·안내 글자에 들어 있으면)
FIELD_WORDS = (r"이름|성명|성함|고객명|담당자명|name|전화|휴대|핸드폰|연락처|phone|tel|mobile|주민|생년|생일|birth|"
               r"이메일|메일|e-?mail|주소|address|계좌|account|카드|card|여권|passport|면허|사번|학번")
FIELD_RX = re.compile(FIELD_WORDS, re.I)
# 표 머리글이 이것이면 그 열 칸을 가린다 (웹)
COLUMN_WORDS = (r"^(이름|성명|성함|고객명|고객 ?이름|담당자|담당자명|연락처|전화|전화번호|휴대폰|휴대전화|핸드폰|이메일|e-?mail|"
                r"주소|주민(등록)?번호|생년월일|계좌|계좌번호|카드번호)$")


def _account_ok(s: str) -> bool:
    """계좌 모양이지만 날짜(2026-12-11)처럼 짧은 것은 뺀다 — 숫자 10자리 이상만."""
    return len(re.sub(r"\D", "", s)) >= 10


def find(text: str) -> list[tuple[str, str]]:
    """글 속 개인정보 모양 [(종류, 찾은 글자)]."""
    out, seen = [], set()
    for kind, rx in _RX:
        for m in rx.finditer(text or ""):
            s = m.group(0)
            if kind == "계좌번호" and (not _account_ok(s) or s in seen):
                continue
            if s not in seen:
                seen.add(s)
                out.append((kind, s))
    return out


def mask_value(v: str) -> str:
    """값 하나를 가린 모양으로. 이름 '홍길동' → '홍*동', 전화 → '010-****-5678', 이메일 → 'ho***@x.com'."""
    v = str(v or "").strip()
    if not v:
        return v
    kinds = {k for k, rx in _RX if rx.fullmatch(v)}
    if "이메일" in kinds:
        user, dom = v.split("@", 1)
        return f"{user[:2]}***@{dom}"
    if "주민등록번호" in kinds:
        d = re.sub(r"\D", "", v)
        return f"{d[:6]}-{d[6]}******"
    if kinds & {"휴대전화", "전화번호"}:
        parts = re.split(r"([-. )]\s?)", v)
        nums = [i for i, p in enumerate(parts) if p.isdigit()]
        if len(nums) >= 3:
            parts[nums[1]] = "*" * len(parts[nums[1]])
            return "".join(parts)
        d = re.sub(r"\D", "", v)
        return d[:3] + "*" * (len(d) - 7) + d[-4:]
    if kinds & {"카드번호", "계좌번호"} or re.fullmatch(r"[\d\- ]{8,}", v):
        n = len(re.sub(r"\D", "", v))
        seen = 0
        out = []
        for ch in v:   # 마지막 4자리만 남김
            if ch.isdigit():
                seen += 1
                out.append(ch if seen > n - 4 else "*")
            else:
                out.append(ch)
        return "".join(out)
    if len(v) <= 1:
        return "*"
    if len(v) == 2:
        return v[0] + "*"
    if len(v) <= 6 and " " not in v:   # 이름처럼 짧은 낱말: 첫·끝 글자만
        return v[0] + "*" * (len(v) - 2) + v[-1]
    keep = max(1, len(v) // 4)   # 주소 같은 긴 글: 앞부분만 남김
    return v[:keep] + "*" * (len(v) - keep)


def mask_text(text: str, words: list[str] | None = None) -> str:
    """글 속 개인정보 모양 + 지정한 낱말을 가린 모양으로 바꾼다 (긴 것부터)."""
    targets = {s for _, s in find(text)} | {w for w in (words or []) if w and w.strip()}
    for s in sorted(targets, key=len, reverse=True):
        text = text.replace(s, mask_value(s))
    return text


def black_boxes(img, boxes: list, fraction: bool = False):
    """PIL 그림에 검은 상자. boxes: [[x, y, w, h]] (fraction=True면 0~1 비율)."""
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    W, H = img.size
    for b in boxes or []:
        try:
            x, y, w, h = (float(t) for t in b[:4])
        except (TypeError, ValueError):
            continue
        if fraction:
            x, y, w, h = x * W, y * H, w * W, h * H
        if w <= 0 or h <= 0:
            continue
        d.rectangle([max(0, x - 2), max(0, y - 2), min(W, x + w + 2), min(H, y + h + 2)], fill=(17, 17, 17))
    return img


def mask_file(path: Path, boxes: list, scale: float = 1.0, quality: int = 70) -> int:
    """저장된 사진 파일에 검은 상자를 칠해 덮어쓴다 (녹화 때). 칠한 개수."""
    if not boxes:
        return 0
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
    black_boxes(im, [[b[0] * scale, b[1] * scale, b[2] * scale, b[3] * scale] for b in boxes])
    im.save(path, "JPEG", quality=quality)
    return len(boxes)


def mask_bytes(data: bytes, boxes: list) -> bytes:
    """반출용: 사진 바이트에 비율 상자를 칠한 새 JPEG (원본 파일은 그대로)."""
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        im = im.convert("RGB")
    black_boxes(im, boxes, fraction=True)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


# ------------------------------------------------------------------ B-1. 웹: 화면 구조에서 위치 찾기

WEB_JS = r"""(() => {
  const FIELD = new RegExp(%FIELD%, 'i');
  const COL = new RegExp(%COL%, 'i');
  const PATS = %PATS%.map((p) => [p[0], new RegExp(p[1], 'g')]);
  const out = [], vw = innerWidth, vh = innerHeight;
  const push = (r) => { if (r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw && out.length < 400) out.push([r.left, r.top, r.width, r.height]); };
  const digits = (s) => s.replace(/\D/g, '').length;
  const hit = (s) => PATS.some(([k, rx]) => { rx.lastIndex = 0; const m = rx.exec(s); return m && (k !== '계좌번호' || digits(m[0]) >= 10); });
  const SKIP = ['hidden', 'button', 'submit', 'reset', 'checkbox', 'radio', 'image', 'file', 'range', 'color'];
  for (const el of document.querySelectorAll('input, textarea, select')) {
    const ty = (el.type || '').toLowerCase();
    if (SKIP.includes(ty)) continue;
    const v = el.tagName === 'SELECT' ? (el.selectedOptions[0]?.text || '') : (el.value || '');
    if (!v.trim()) continue;
    let lab = [el.name, el.id, el.placeholder, el.getAttribute('aria-label'), el.autocomplete].join(' ');
    if (el.labels) for (const l of el.labels) lab += ' ' + l.textContent;
    if (ty === 'password' || ty === 'email' || ty === 'tel' || FIELD.test(lab) || hit(v)) push(el.getBoundingClientRect());
  }
  const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n, cnt = 0;
  while ((n = tw.nextNode()) && cnt++ < 8000) {
    const s = n.nodeValue;
    if (!s || s.length < 5 || !/\d|@/.test(s)) continue;
    for (const [k, rx] of PATS) {
      rx.lastIndex = 0; let m;
      while ((m = rx.exec(s))) {
        if (k === '계좌번호' && digits(m[0]) < 10) continue;
        const r = document.createRange(); r.setStart(n, m.index); r.setEnd(n, m.index + m[0].length);
        for (const rr of r.getClientRects()) push(rr);
      }
    }
  }
  for (const tb of document.querySelectorAll('table')) {
    const head = tb.tHead?.rows[0] || tb.rows[0];
    if (!head) continue;
    const idx = [...head.cells].map((c, i) => (COL.test(c.textContent.trim()) ? i : -1)).filter((i) => i >= 0);
    if (!idx.length) continue;
    for (const row of tb.rows) {
      if (row === head) continue;
      for (const i of idx) { const c = row.cells[i]; if (c && c.tagName === 'TD' && c.textContent.trim()) push(c.getBoundingClientRect()); }
    }
  }
  return { w: vw, boxes: out };
})()"""
WEB_JS = (WEB_JS.replace("%FIELD%", json.dumps(FIELD_WORDS)).replace("%COL%", json.dumps(COLUMN_WORDS))
          .replace("%PATS%", json.dumps([[k, p] for k, p in PATTERNS], ensure_ascii=False)))


# ------------------------------------------------------------------ B-2. 창: 접근성 항목에서 위치 찾기

def window_boxes(root_hwnd: int, left: int, top: int, scale: float, budget: float = 0.25, limit: int = 300) -> list:
    """창 안의 개인정보 입력 칸·글자 위치 [[x, y, w, h]] (창 사진 좌표). 시간·개수 제한 안에서만 찾는다."""
    try:
        import uiautomation as auto
    except Exception:
        return []
    t0 = time.monotonic()
    out = []
    try:
        root = auto.ControlFromHandle(root_hwnd)
        for c, _depth in auto.WalkControl(root, maxDepth=12):
            if time.monotonic() - t0 > budget or limit <= 0:
                break
            limit -= 1
            try:
                t = c.ControlTypeName
                name = str(c.Name or "")
                hit = False
                if t in ("EditControl", "ComboBoxControl"):
                    val = ""
                    try:
                        val = str(c.GetValuePattern().Value or "")
                    except Exception:
                        pass
                    label = f"{name} {c.AutomationId or ''}"
                    hit = bool(val.strip()) and (bool(getattr(c, "IsPassword", False)) or FIELD_RX.search(label) or find(val))
                elif t in ("TextControl", "DataItemControl", "ListItemControl", "TreeItemControl") and name:
                    hit = bool(find(name))
                if hit:
                    r = c.BoundingRectangle
                    out.append([(r.left - left) / scale, (r.top - top) / scale, (r.right - r.left) / scale, (r.bottom - r.top) / scale])
            except Exception:
                continue
    except Exception:
        return out
    return out


# ------------------------------------------------------------------ A. 반출할 때 (매뉴얼 PDF)

def settings_path(rec_dir: Path) -> Path:
    return rec_dir / "privacy.json"


def load_settings(rec_dir: Path) -> dict:
    p = settings_path(rec_dir)
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        d = {}
    return {"boxes": d.get("boxes") or {}, "skip": d.get("skip") or [], "words": d.get("words") or []}


def save_settings(rec_dir: Path, body: dict) -> dict:
    """사용자가 고른 가리기 설정 저장 (사진 상자는 0~1 비율)."""
    boxes = {}
    for k, v in (body.get("boxes") or {}).items():
        if not isinstance(k, str) or ".." in k or not isinstance(v, list):
            continue
        ok = []
        for b in v[:200]:
            try:
                x, y, w, h = (min(1.0, max(0.0, float(t))) for t in b[:4])
            except (TypeError, ValueError):
                continue
            if w > 0.002 and h > 0.002:
                ok.append([round(x, 4), round(y, 4), round(w, 4), round(h, 4)])
        if ok:
            boxes[k] = ok
    d = {"boxes": boxes,
         "skip": [str(s)[:200] for s in (body.get("skip") or [])][:500],
         "words": [str(s).strip()[:100] for s in (body.get("words") or []) if str(s).strip()][:200]}
    settings_path(rec_dir).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return d


def _events(rec_dir: Path) -> list[dict]:
    try:
        d = json.loads((rec_dir / "events.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    return d.get("events", []) if isinstance(d, dict) else d


def candidates(rec_dir: Path, md: str) -> list[dict]:
    """반출 때 가릴 글자 후보 [{text, masked, why}] — 개인정보 칸에 입력한 값 + 매뉴얼 속 개인정보 모양 글자."""
    out, seen = [], set()

    def add(text: str, why: str):
        text = str(text or "").strip()
        if len(text) < 2 or text in seen or text == "***":
            return
        seen.add(text)
        out.append({"text": text, "masked": mask_value(text), "why": why})

    for e in _events(rec_dir):
        if e.get("type") not in ("input", "change", "fill"):
            continue
        v = str(e.get("value") or "")
        if not v.strip() or e.get("password") or e.get("input_type") == "password":
            continue
        el = e.get("element") or {}
        label = " ".join(str(x or "") for x in (e.get("label"), e.get("name"), e.get("id"), el.get("name"), el.get("automation_id")))
        if e.get("input_type") in ("email", "tel") or FIELD_RX.search(label):
            add(v, f"'{(e.get('label') or el.get('name') or e.get('name') or '입력 칸').strip()[:20]}' 칸에 입력한 값")
        elif find(v):
            add(v, f"{find(v)[0][0]} 모양 입력값")
    for kind, s in find(md):
        add(s, f"{kind} 모양 글자")
    return out


def mask_manual(rec_dir: Path, md: str) -> str:
    """반출용 매뉴얼 글: 후보(해제한 것 제외) + 사용자가 더한 낱말을 가린다. 원본 파일은 그대로."""
    st = load_settings(rec_dir)
    skip = set(st["skip"])
    words = [c["text"] for c in candidates(rec_dir, md) if c["text"] not in skip] + st["words"]
    # 그림 주소(![..](경로))는 건드리지 않는다
    parts = re.split(r"(!\[[^\]]*\]\([^)]*\))", md)
    return "".join(p if p.startswith("![") else _mask_only(p, words, skip) for p in parts)


def _mask_only(text: str, words: list[str], skip: set) -> str:
    targets = {s for _, s in find(text) if s not in skip} | {w for w in words if w}
    for s in sorted(targets, key=len, reverse=True):
        text = text.replace(s, mask_value(s))
    return text


def _selftest() -> None:
    assert mask_value("홍길동") == "홍*동" and mask_value("김수") == "김*"
    assert mask_value("010-1234-5678") == "010-****-5678", mask_value("010-1234-5678")
    assert mask_value("01012345678") == "010****5678", mask_value("01012345678")
    assert mask_value("900101-1234567") == "900101-1******"
    assert mask_value("hong@example.com") == "ho***@example.com"
    assert mask_value("1234-5678-9012-3456") == "****-****-****-3456"
    assert [k for k, _ in find("날짜 2026-12-11, 계좌 110-123-456789, 전화 02-123-4567")] == ["전화번호", "계좌번호"], find("날짜 2026-12-11, 계좌 110-123-456789, 전화 02-123-4567")
    assert mask_text("연락처 010-1234-5678 / 홍길동", ["홍길동"]) == "연락처 010-****-5678 / 홍*동"
    assert not find("2026-12-11 거래 1,234,567원 주문번호 12345")
    print("privacy selftest OK")


if __name__ == "__main__":
    _selftest()
