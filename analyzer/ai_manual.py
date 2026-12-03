"""녹화 없이 AI가 매뉴얼 작성: 업무 설명 + 참고 자료(글·파일·화면 사진) → 되묻기 → 매뉴얼.

만든 매뉴얼은 녹화 매뉴얼과 같은 곳에 둔다 (매뉴얼 탭의 고치기·수정 검토·물어보기·PDF를 그대로 쓰기 위해).
  recordings/<id>/events.json   {"kind": "ai_manual", ...}  (녹화 이벤트 없음 — '녹화 없이 AI 작성' 표시)
  recordings/<id>/ai_manual.json  설명·답·참고 자료 이름·모델
  recordings/<id>/manual_images/  참고로 올린 화면 사진 (매뉴얼 '참고 화면'에 들어감)
  manuals/<id>.md
참고 파일: txt·md·csv / xlsx(시트·머리글·앞 몇 줄) / docx(본문 글) / pdf(본문 글, pypdf) / 이미지(AI에게 함께 보여 줌)
"""
import csv
import io
import json
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

from .common import MANUALS_DIR, RECORDINGS_DIR, fill_prompt, load_prompt
from .josa import fix_josa
from .llm_client import generate, generate_json, last_model

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
TEXT_LIMIT = 12000   # 참고 자료 글은 이만큼까지 AI에게 보냄


def extract_text(path: Path, limit: int = 6000) -> str:
    """참고 파일에서 글 꺼내기."""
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
        if ext == ".docx":   # 워드: 추가 설치 없이 본문 글만 (zip 안의 XML)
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


def reference(files: list[Path], pasted: str) -> tuple[str, list[Path]]:
    """참고 자료 → (AI에게 줄 글, 함께 보여 줄 이미지들)."""
    parts, images = [], []
    if pasted.strip():
        parts.append(f"### 붙여 넣은 글\n{pasted.strip()[:6000]}")
    for f in files:
        if f.suffix.lower() in IMAGE_EXT:
            images.append(f)
            parts.append(f"### 화면 사진: {f.name} (이미지로 함께 보냄)")
        else:
            t = extract_text(f)
            if t.strip():
                parts.append(f"### 파일: {f.name}\n{t}")
    return ("\n\n".join(parts)[:TEXT_LIMIT] or "(없음)"), images[:6]


def clarify(title: str, description: str, ref_text: str, images: list[Path]) -> dict:
    res = generate_json(fill_prompt(load_prompt("ai_manual_clarify"), TITLE=title, DESCRIPTION=description, REFERENCE=ref_text),
                        [(f"참고 화면 {p.name}", p) for p in images], timeout=30)   # 화면에서 기다리므로 짧게 (막히면 다음 모델)
    res = res if isinstance(res, dict) else {}
    qs = []
    for q in (res.get("questions") or [])[:5]:
        if isinstance(q, dict) and str(q.get("question", "")).strip():
            ch = [fix_josa(str(c))[:80] for c in (q.get("choices") or []) if str(c).strip()][:4]
            qs.append({"id": f"q{len(qs) + 1}", "question": fix_josa(str(q["question"]))[:200], "choices": ch,
                       "default": fix_josa(str(q.get("default") or (ch[0] if ch else "")))[:80]})
    return {"understood": fix_josa(str(res.get("understood") or ""))[:400], "questions": qs, "model": last_model()}


def _safe(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣_]+", "_", s).strip("_")[:30] or "매뉴얼"


def create(title: str, description: str, answers: list[dict], ref_text: str, files: list[Path], images: list[Path]) -> str:
    """매뉴얼을 써서 저장하고 id를 돌려준다."""
    ans = "\n".join(f"- {a.get('question')}: {a.get('answer')}" for a in answers if str(a.get("answer", "")).strip()) or "(없음)"
    md = generate(fill_prompt(load_prompt("ai_manual"), TITLE=title, DESCRIPTION=description, ANSWERS=ans, REFERENCE=ref_text),
                  [(f"참고 화면 {p.name}", p) for p in images], timeout=60).strip()
    md = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", md).strip()
    if not md.startswith("#"):
        md = f"# {title}\n\n{md}"
    md = fix_josa(md)
    rid = f"AI작성_{_safe(title)}_{datetime.now():%Y%m%d_%H%M%S}"
    d = RECORDINGS_DIR / rid
    (d / "manual_images").mkdir(parents=True, exist_ok=True)
    img_lines = []
    for p in images:   # 참고로 올린 화면 사진은 매뉴얼 끝 '참고 화면'에
        dest = d / "manual_images" / p.name
        shutil.copy2(p, dest)
        img_lines.append(f"![참고 화면: {p.stem}](../recordings/{rid}/manual_images/{p.name})")
    if img_lines:
        md += "\n\n## 참고 화면\n\n" + "\n\n".join(img_lines) + "\n"
    now = datetime.now().isoformat(timespec="seconds")
    (d / "events.json").write_text(json.dumps({"kind": "ai_manual", "name": title, "event_count": 0, "started_at": now,
                                               "start_url": "", "source_file": "녹화 없이 AI 작성", "events": []},
                                              ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "ai_manual.json").write_text(json.dumps({"title": title, "description": description, "answers": answers,
                                                  "references": [f.name for f in files], "model": last_model(), "created": now},
                                                 ensure_ascii=False, indent=2), encoding="utf-8")
    MANUALS_DIR.mkdir(exist_ok=True)
    (MANUALS_DIR / f"{rid}.md").write_text(md + ("\n" if not md.endswith("\n") else ""), encoding="utf-8")
    return rid
