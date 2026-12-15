"""📚 매뉴얼 배경지식: 매뉴얼을 만들기 전에 AI에게 미리 알려 줄 내용 (내가 원하는 매뉴얼을 만들게).

- 공통 배경지식 (manual_guide.json, 개인 설정 — 배포·GitHub에 넣지 않음):
    background  회사·업무 배경 (시스템 이름, 용어, 부서 규칙)
    reader/tone/detail  읽는 사람 · 문체 · 자세한 정도
    rules       작성 규칙 (자유 글)
    example     원하는 매뉴얼 예시 (어투·구성만 참고, 내용은 베끼지 않음)
    sections    매뉴얼 끝에 더할 내 섹션 [{name, hint}] (예: 관련 규정, 문의처)
    files       참고 파일 (uploads/_manual_guide/) — 글을 꺼내 함께 전달
- 이번 매뉴얼에만 줄 내용: recordings/<id>/manual_brief.json {"text": ...}
AI를 끄면 쓰이지 않는다 (규칙 기반 매뉴얼은 '내 섹션' 자리만 만들어 둠).
"""
import csv
import json
import re
import zipfile
from pathlib import Path

from .common import RECORDINGS_DIR

ROOT = Path(__file__).resolve().parent.parent
GUIDE_FILE = ROOT / "manual_guide.json"
GUIDE_DIR = ROOT / "uploads" / "_manual_guide"
FILE_EXT = {".txt", ".md", ".csv", ".xlsx", ".xlsm", ".docx", ".pdf"}
MAX_FILES = 10
LIMITS = {"background": 4000, "rules": 1500, "example": 5000, "brief": 2000}
GUIDE_LIMIT = 14000   # AI에게 보내는 배경지식 전체 길이 상한 (요금·속도)
READERS = ["처음 하는 신입 직원", "업무를 아는 담당자", "다른 부서 사람(인수인계)"]
TONES = ["합니다체 문장", "개조식 (~함, ~할 것)"]
DETAILS = ["간단히", "보통", "자세히"]


def extract_text(path: Path, limit: int = 6000) -> str:
    """참고 파일에서 글 꺼내기 (txt·md·csv·엑셀·워드·PDF, 추가 설치 없음)."""
    ext = path.suffix.lower()
    try:
        if ext in (".txt", ".md"):
            for enc in ("utf-8-sig", "cp949"):
                try:
                    return path.read_text(encoding=enc)[:limit]
                except UnicodeDecodeError:
                    continue
        if ext == ".csv":
            for enc in ("utf-8-sig", "cp949"):
                try:
                    with open(path, encoding=enc, newline="") as f:
                        rows = list(csv.reader(f))[:30]
                    return "\n".join(",".join(r) for r in rows)[:limit]
                except UnicodeDecodeError:
                    continue
        if ext in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets[:5]:
                out.append(f"[시트: {ws.title}]")
                for i, r in enumerate(ws.iter_rows(values_only=True)):
                    if i >= 15:
                        break
                    out.append(", ".join("" if v is None else str(v) for v in r))
            return "\n".join(out)[:limit]
        if ext == ".docx":   # 워드: 본문 글만 (zip 안의 XML)
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
            paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
            text = "\n".join("".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, re.S)) for p in paras)
            return re.sub(r"\n{3,}", "\n\n", text)[:limit]
        if ext == ".pdf":
            from pypdf import PdfReader
            r = PdfReader(str(path))
            return "\n".join((pg.extract_text() or "") for pg in r.pages[:30])[:limit]
    except Exception as e:
        return f"(읽지 못함: {str(e)[:80]})"
    return ""


def _txt(v, n: int) -> str:
    return str(v or "").replace("\r\n", "\n").strip()[:n]


def load() -> dict:
    """공통 배경지식 (없으면 빈 기본값)."""
    g = {}
    if GUIDE_FILE.exists():
        try:
            g = json.loads(GUIDE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            g = {}
    files = sorted(p.name for p in GUIDE_DIR.glob("*") if p.is_file()) if GUIDE_DIR.exists() else []
    return {"enabled": g.get("enabled", True), "background": g.get("background", ""), "reader": g.get("reader", ""),
            "tone": g.get("tone", ""), "detail": g.get("detail", ""), "rules": g.get("rules", ""),
            "example": g.get("example", ""), "sections": g.get("sections", []), "files": files,
            "options": {"reader": READERS, "tone": TONES, "detail": DETAILS}}


def save(body: dict) -> dict:
    """화면에서 받은 배경지식을 검사해 저장."""
    secs = []
    for s in body.get("sections") or []:
        if isinstance(s, dict) and _txt(s.get("name"), 30):
            secs.append({"name": re.sub(r"[#\n]", "", _txt(s.get("name"), 30)), "hint": _txt(s.get("hint"), 200)})
    g = {"enabled": bool(body.get("enabled", True)),
         "background": _txt(body.get("background"), LIMITS["background"]),
         "reader": _txt(body.get("reader"), 40), "tone": _txt(body.get("tone"), 40), "detail": _txt(body.get("detail"), 20),
         "rules": _txt(body.get("rules"), LIMITS["rules"]), "example": _txt(body.get("example"), LIMITS["example"]),
         "sections": secs[:8]}
    GUIDE_FILE.write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
    return load()


def add_files(files) -> list[str]:
    """참고 파일 올리기 (werkzeug FileStorage 목록). 올린 이름 목록."""
    GUIDE_DIR.mkdir(parents=True, exist_ok=True)
    names = []
    for f in files:
        name = Path(f.filename or "").name
        if Path(name).suffix.lower() not in FILE_EXT:
            continue
        if len(list(GUIDE_DIR.glob("*"))) >= MAX_FILES:
            break
        safe = re.sub(r'[\\/:*?"<>|]+', "_", name)[:80]
        f.save(GUIDE_DIR / safe)
        names.append(safe)
    return names


def remove_file(name: str) -> None:
    p = GUIDE_DIR / Path(name).name
    if p.is_file():
        p.unlink()


def brief(rid: str) -> str:
    """이번 매뉴얼에만 줄 내용."""
    p = RECORDINGS_DIR / rid / "manual_brief.json"
    try:
        return _txt(json.loads(p.read_text(encoding="utf-8")).get("text"), LIMITS["brief"]) if p.exists() else ""
    except (OSError, ValueError):
        return ""


def save_brief(rid: str, text: str) -> None:
    d = RECORDINGS_DIR / rid
    if (d / "events.json").exists():
        (d / "manual_brief.json").write_text(json.dumps({"text": _txt(text, LIMITS["brief"])}, ensure_ascii=False), encoding="utf-8")


def sections(g: dict | None = None) -> list[dict]:
    g = g or load()
    return g["sections"] if g.get("enabled", True) else []


def prompt_block(rid: str = "") -> str:
    """AI 프롬프트에 넣을 배경지식 글. 아무것도 없으면 '(없음)'."""
    g = load()
    parts = []
    if g["enabled"]:
        if g["background"]:
            parts.append(f"[회사·업무 배경]\n{g['background']}")
        style = [f"읽는 사람: {g['reader']}" if g["reader"] else "", f"문체: {g['tone']}" if g["tone"] else "",
                 f"자세한 정도: {g['detail']}" if g["detail"] else ""]
        if any(style):
            parts.append("[작성 방식]\n" + "\n".join(s for s in style if s))
        if g["rules"]:
            parts.append(f"[작성 규칙]\n{g['rules']}")
        if g["example"]:
            parts.append(f"[원하는 매뉴얼 예시 — 어투·구성·용어만 참고하고 내용은 베끼지 말 것]\n{g['example']}")
        refs = []
        for name in g["files"]:
            t = extract_text(GUIDE_DIR / name, 4000).strip()
            if t:
                refs.append(f"### {name}\n{t}")
        if refs:
            parts.append("[참고 자료]\n" + "\n\n".join(refs))
    b = brief(rid) if rid else ""
    if b:
        parts.append(f"[이번 매뉴얼에 대한 요청 — 가장 우선]\n{b}")
    return ("\n\n".join(parts)[:GUIDE_LIMIT]) or "(없음)"
