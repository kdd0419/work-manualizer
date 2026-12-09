"""포털 매뉴얼 저장·검사·보여 주기.

올릴 수 있는 파일:
  - 📦 공유용 묶음(zip): 개인 업무 도우미의 '공유용 내보내기' — manifest.json + manual.md + images/ + manual.pdf
  - PDF 하나
저장: <데이터 폴더>/manuals/<매뉴얼 번호>/v<버전>/ (manual.md · images/ · manual.pdf). 버전마다 통째로 보관해 언제든 되돌릴 수 있다.

안전:
  - 묶음 안 경로 검사 (../ 나 절대 경로 거절), 허용한 파일만 꺼냄, 압축 해제 크기·개수 제한 (압축 폭탄 방지)
  - 매뉴얼 글의 HTML 태그는 글자로 바꿔 실행되지 않게, 링크·사진 주소는 묶음 안 사진과 http(s)만 허용
"""
import io
import json
import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath

import markdown

from . import db

STORE = db.DATA / "manuals"
IMG_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
MAX_UNZIP = 150 * 1024 * 1024    # 풀었을 때 전체 크기
MAX_FILES = 1000
MAX_MD = 2 * 1024 * 1024


class BadFile(ValueError):
    """올린 파일 문제 (사용자에게 그대로 보여 줌)."""


# ------------------------------------------------------------------ 올린 파일 읽기

def read_upload(name: str, data: bytes) -> dict:
    """올린 파일 → {"title", "md", "pdf", "images": {경로: 바이트}, "source", "kind"}"""
    low = name.lower()
    if data[:5] == b"%PDF-" or low.endswith(".pdf"):
        if data[:5] != b"%PDF-":
            raise BadFile("PDF 파일이 아니거나 손상되었습니다.")
        return {"title": Path(name).stem, "md": None, "pdf": data, "images": {}, "source": "", "kind": "pdf"}
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise BadFile("📦 공유용 묶음(.zip) 또는 PDF 파일만 올릴 수 있습니다.")
    z = zipfile.ZipFile(io.BytesIO(data))
    infos = [i for i in z.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_UNZIP:
        raise BadFile("묶음이 너무 큽니다 (풀었을 때 150MB·파일 1000개까지).")
    files: dict[str, zipfile.ZipInfo] = {}
    for i in infos:
        n = i.filename
        parts = PurePosixPath(n).parts
        if n.startswith(("/", "\\")) or "\\" in n or ".." in parts or ":" in n:
            raise BadFile("묶음 안에 허용하지 않는 경로가 있습니다.")
        files[n] = i
    if "manifest.json" not in files or "manual.md" not in files:
        raise BadFile("개인 업무 도우미의 '📦 공유용 내보내기'로 만든 묶음이 아닙니다 (manifest.json·manual.md 없음).")
    try:
        man = json.loads(z.read("manifest.json").decode("utf-8"))
    except Exception:
        raise BadFile("묶음 정보(manifest.json)를 읽을 수 없습니다.")
    if man.get("format") != "ai-manual-package":
        raise BadFile("알 수 없는 묶음 형식입니다.")
    if files["manual.md"].file_size > MAX_MD:
        raise BadFile("매뉴얼 글이 너무 깁니다.")
    try:
        md = z.read("manual.md").decode("utf-8")
    except UnicodeDecodeError:
        raise BadFile("매뉴얼 글의 글자 형식(UTF-8)이 맞지 않습니다.")
    pdf = z.read("manual.pdf") if "manual.pdf" in files else None
    if pdf is not None and pdf[:5] != b"%PDF-":
        pdf = None
    images = {n: z.read(n) for n in files if n.startswith("images/") and Path(n).suffix.lower() in IMG_EXT}
    return {"title": str(man.get("title") or "")[:100], "md": md, "pdf": pdf, "images": images,
            "source": str(man.get("source") or "")[:200], "kind": "package"}


# ------------------------------------------------------------------ 저장

def vdir(mid: int, ver: int) -> Path:
    return STORE / str(int(mid)) / f"v{int(ver)}"


def save_version(mid: int, ver: int, md: str | None, pdf: bytes | None, images: dict[str, bytes] | None = None,
                 copy_images_from: int | None = None) -> None:
    d = vdir(mid, ver)
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    if md is not None:
        (d / "manual.md").write_text(md, encoding="utf-8")
    if pdf:
        (d / "manual.pdf").write_bytes(pdf)
    if copy_images_from is not None and (vdir(mid, copy_images_from) / "images").exists():
        shutil.copytree(vdir(mid, copy_images_from) / "images", d / "images")
    for n, b in (images or {}).items():
        p = d / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)


def copy_version(mid: int, src: int, dst: int) -> None:
    if vdir(mid, dst).exists():
        shutil.rmtree(vdir(mid, dst))
    shutil.copytree(vdir(mid, src), vdir(mid, dst))


def read_md(mid: int, ver: int) -> str | None:
    p = vdir(mid, ver) / "manual.md"
    return p.read_text(encoding="utf-8") if p.exists() else None


def has_pdf(mid: int, ver: int) -> bool:
    return (vdir(mid, ver) / "manual.pdf").exists()


def file_path(mid: int, ver: int, sub: str) -> Path | None:
    """버전 폴더 안 파일 (경로 조작 방지)."""
    base = vdir(mid, ver).resolve()
    p = (base / sub).resolve()
    return p if base in p.parents and p.is_file() else None


def steps_of(md: str | None) -> int:
    if not md or "## 처리 순서" not in md:
        return 0
    return len(re.findall(r"(?m)^\d+\. ", md.split("## 처리 순서", 1)[1].split("\n## ", 1)[0]))


def package_zip(mid: int, ver: int, title: str) -> bytes:
    """내려받기용 묶음 (개인 업무 도우미의 공유용 묶음과 같은 형식)."""
    d = vdir(mid, ver)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps({"format": "ai-manual-package", "version": 1, "title": title,
                                                "exported_from": "부서 매뉴얼 포털", "portal_version": ver},
                                               ensure_ascii=False, indent=2))
        for p in sorted(d.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(d).as_posix())
    return buf.getvalue()


# ------------------------------------------------------------------ 보여 주기 (안전한 HTML)

def render(md: str, mid: int, ver: int) -> str:
    """매뉴얼 글 → HTML. 글 안의 HTML 태그는 실행되지 않게 글자로 바꾸고, 주소는 허용한 것만 남긴다."""
    html = markdown.markdown(md.replace("<", "&lt;"), extensions=["tables", "sane_lists"], lazy_ol=False)

    def fix(m: re.Match) -> str:
        attr, url = m.group(1), m.group(2)
        if url.startswith("images/") and ".." not in url:
            return f'{attr}="/api/manuals/{int(mid)}/v/{int(ver)}/{url}"'
        if attr == "href" and re.match(r"https?://", url, re.I):
            return f'href="{url}" target="_blank" rel="noopener noreferrer"'
        return f'{attr}="#"' if attr == "href" else 'src=""'
    return re.sub(r'(href|src)="([^"]*)"', fix, html)
