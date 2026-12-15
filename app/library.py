"""📁 내 매뉴얼 정리 (개인용): 분류별 매뉴얼 목록 · 녹화(매뉴얼) 이름 바꾸기 · 여러 매뉴얼 한꺼번에 찾아 바꾸기 (AI 없이).

저장: manual_library.json (회사·PC별 설정 — GitHub·배포 묶음에 넣지 않음)
  {"departments": ["인사팀", ...], "assign": {"<녹화 id>": "인사팀"}}
한꺼번에 바꾸기의 마지막 작업은 runs/_bulk_replace_last.json 에 남겨 '방금 바꾼 것 되돌리기'에 쓴다.
"""
import hashlib
import json
import re
import time
from pathlib import Path

from analyzer.common import MACROS_DIR, MANUALS_DIR, RECORDINGS_DIR, read_json

ROOT = Path(__file__).resolve().parent.parent
LIB_FILE = ROOT / "manual_library.json"
LAST_REPLACE = ROOT / "runs" / "_bulk_replace_last.json"
MAX_DEPT = 30          # 분류 이름 길이
MAX_FIND = 500         # 찾을 내용 길이


class LibraryError(ValueError):
    """사용자에게 그대로 보여 줄 오류."""


# ------------------------------------------------------------------ 분류

def load() -> dict:
    if LIB_FILE.exists():
        try:
            d = json.loads(LIB_FILE.read_text(encoding="utf-8"))
            return {"departments": list(d.get("departments", [])), "assign": dict(d.get("assign", {}))}
        except Exception:
            pass
    return {"departments": [], "assign": {}}


def save(d: dict) -> None:
    LIB_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def _clean_dept(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not name:
        raise LibraryError("분류 이름을 입력하세요.")
    if len(name) > MAX_DEPT:
        raise LibraryError(f"분류 이름은 {MAX_DEPT}자 이내로 입력하세요.")
    if name in ("전체", "분류 없음"):
        raise LibraryError(f"'{name}'은(는) 분류 이름으로 쓸 수 없습니다.")
    return name


def add_dept(name: str) -> dict:
    d, name = load(), _clean_dept(name)
    if name in d["departments"]:
        raise LibraryError(f"'{name}' 분류가 이미 있습니다.")
    d["departments"].append(name)
    save(d)
    return d


def rename_dept(old: str, new: str) -> dict:
    d, new = load(), _clean_dept(new)
    if old not in d["departments"]:
        raise LibraryError(f"'{old}' 분류가 없습니다.")
    if new != old and new in d["departments"]:
        raise LibraryError(f"'{new}' 분류가 이미 있습니다.")
    d["departments"] = [new if x == old else x for x in d["departments"]]
    d["assign"] = {k: (new if v == old else v) for k, v in d["assign"].items()}
    save(d)
    return d


def delete_dept(name: str) -> dict:
    """분류를 지운다. 그 분류 매뉴얼은 '분류 없음'으로 (매뉴얼 자체는 지우지 않음)."""
    d = load()
    if name not in d["departments"]:
        raise LibraryError(f"'{name}' 분류가 없습니다.")
    d["departments"].remove(name)
    d["assign"] = {k: v for k, v in d["assign"].items() if v != name}
    save(d)
    return d


def assign(rids: list[str], dept: str) -> dict:
    """매뉴얼들의 분류를 정한다. dept가 ''이면 분류 없음."""
    d = load()
    if dept and dept not in d["departments"]:
        raise LibraryError(f"'{dept}' 분류가 없습니다. 먼저 분류를 추가하세요.")
    for rid in rids:
        _check_rid(rid)
        if dept:
            d["assign"][rid] = dept
        else:
            d["assign"].pop(rid, None)
    save(d)
    return d


# ------------------------------------------------------------------ 목록

def _check_rid(rid: str) -> Path:
    d = RECORDINGS_DIR / rid
    if not rid or "/" in rid or "\\" in rid or ".." in rid or not (d / "events.json").exists():
        raise LibraryError("녹화를 찾을 수 없습니다.")
    return d


def _manual_title(md: str) -> str:
    m = re.search(r"^# (.+)$", md, re.M)
    return m.group(1).strip() if m else ""


def items(q: str = "") -> dict:
    """매뉴얼이 있는 녹화 목록 + 분류별 수. q가 있으면 이름·매뉴얼 내용에 그 말이 있는 것만."""
    lib = load()
    q = (q or "").strip()
    out = []
    if RECORDINGS_DIR.exists():
        for d in RECORDINGS_DIR.iterdir():
            mp = MANUALS_DIR / f"{d.name}.md"
            if not (d / "events.json").exists() or not mp.exists() or d.name.startswith("eval_"):
                continue
            ev = read_json(d / "events.json")
            md = mp.read_text(encoding="utf-8")
            name = ev.get("name", "") or d.name
            if q and q.lower() not in name.lower() and q.lower() not in md.lower():
                continue
            steps = len(re.findall(r"^\d+\. ", md.split("## 처리 순서", 1)[-1].split("\n## ", 1)[0], re.M)) \
                if "## 처리 순서" in md else 0
            out.append({"id": d.name, "name": name, "kind": ev.get("kind", "web"),
                        "dept": lib["assign"].get(d.name, ""), "steps": steps,
                        "edited": (d / "manual_edited.json").exists(),
                        "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(mp.stat().st_mtime)),
                        "hits": md.lower().count(q.lower()) if q else 0})
    out.sort(key=lambda x: x["updated"], reverse=True)
    # 분류별 수는 검색과 상관없이 전체 매뉴얼 기준
    counts: dict[str, int] = {}
    unassigned = 0
    if RECORDINGS_DIR.exists():
        for d in RECORDINGS_DIR.iterdir():
            if (MANUALS_DIR / f"{d.name}.md").exists() and (d / "events.json").exists() and not d.name.startswith("eval_"):
                dept = lib["assign"].get(d.name, "")
                if dept in lib["departments"]:
                    counts[dept] = counts.get(dept, 0) + 1
                else:
                    unassigned += 1
    return {"departments": [{"name": x, "count": counts.get(x, 0)} for x in lib["departments"]],
            "unassigned": unassigned, "items": [{**i, "dept": i["dept"] if i["dept"] in lib["departments"] else ""} for i in out]}


# ------------------------------------------------------------------ 지우기 (보관함으로 옮김 · 되돌리기)
# 바로 지우지 않고 trash/<시각>/ 로 옮긴다. 마지막으로 지운 것은 [↶ 되돌리기]로 제자리에 돌려놓는다.
# mode "manual": 매뉴얼 글(manuals/<id>.md)만 — 녹화·매크로는 남아 ③ 매뉴얼에서 다시 만들 수 있다
# mode "all":    녹화 폴더·매뉴얼·매크로·실행 결과까지 — AI 직원·업무 연결이 쓰는 매크로면 막는다

TRASH_DIR = ROOT / "trash"
LAST_DELETE = TRASH_DIR / "_last_delete.json"


def _users_of(rid: str) -> list[str]:
    """이 녹화의 매크로를 쓰는 AI 직원·업무 연결 이름."""
    out = []
    for folder, kind in ((ROOT / "staff", "AI 직원"), (ROOT / "chains", "업무 연결")):
        if not folder.exists():
            continue
        for f in folder.glob("*.json"):
            try:
                text = f.read_text(encoding="utf-8")
            except Exception:
                continue
            if f'"{rid}"' in text or f"{rid}.json" in text:
                try:
                    name = json.loads(text).get("name") or f.stem
                except Exception:
                    name = f.stem
                out.append(f"{kind} '{name}'")
    return out


def delete_items(rids: list[str], mode: str = "manual") -> dict:
    """매뉴얼(또는 녹화 통째)을 보관함으로 옮긴다. 돌려주는 값: {"count", "names"}."""
    if mode not in ("manual", "all"):
        raise LibraryError("지우는 방식을 알 수 없습니다.")
    rids = [r for r in dict.fromkeys(rids) if r]
    if not rids:
        raise LibraryError("지울 매뉴얼을 고르세요.")
    names = {}
    for rid in rids:
        d = _check_rid(rid)
        names[rid] = read_json(d / "events.json").get("name", "") or rid
        if mode == "all":
            users = _users_of(rid)
            if users:
                from analyzer.josa import fix_josa
                raise LibraryError(fix_josa(f"'{names[rid]}'의 매크로를 {', '.join(users)}이(가) 쓰고 있어 녹화까지 삭제할 수 없습니다. "
                                            "먼저 그 업무에서 빼거나, '매뉴얼만 삭제'를 고르세요."))
    stamp = time.strftime("%Y%m%d_%H%M%S")
    box = TRASH_DIR / stamp
    n = 1
    while box.exists():
        box, n = TRASH_DIR / f"{stamp}_{n}", n + 1
    lib = load()
    moved, depts = [], {}
    for rid in rids:
        srcs = [MANUALS_DIR / f"{rid}.md"]
        if mode == "all":
            srcs += [RECORDINGS_DIR / rid, MACROS_DIR / f"{rid}.json"]
            runs = ROOT / "runs"
            if runs.exists():
                srcs += [p for p in runs.glob(f"{rid}_*")   # 실행 결과 폴더: <id>_<날짜_시각>만 (이름이 비슷한 다른 녹화 제외)
                         if p.is_dir() and re.fullmatch(r"\d{8}_\d{6}", p.name[len(rid) + 1:])]
            if rid in lib["assign"]:
                depts[rid] = lib["assign"].pop(rid)
        for src in srcs:
            if not src.exists():
                continue
            dst = box / src.relative_to(ROOT)
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            moved.append([str(src.relative_to(ROOT)), str(dst.relative_to(ROOT))])
    if depts:
        save(lib)
    TRASH_DIR.mkdir(exist_ok=True)
    LAST_DELETE.write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M"), "mode": mode, "names": list(names.values()),
                                       "moved": moved, "depts": depts}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"count": len(rids), "names": list(names.values())}


def last_delete() -> dict | None:
    """마지막으로 지운 것 (되돌리기 단추용)."""
    if not LAST_DELETE.exists():
        return None
    try:
        d = json.loads(LAST_DELETE.read_text(encoding="utf-8"))
        return {"at": d.get("at", ""), "mode": d.get("mode", ""), "names": d.get("names", [])}
    except Exception:
        return None


def undo_delete() -> dict:
    """마지막으로 지운 것을 제자리로 돌려놓는다 (그 사이 같은 이름이 새로 생겼으면 그것은 건너뜀)."""
    if not LAST_DELETE.exists():
        raise LibraryError("되돌릴 삭제가 없습니다.")
    d = json.loads(LAST_DELETE.read_text(encoding="utf-8"))
    back, skipped = 0, []
    for src, dst in d.get("moved", []):
        s, t = ROOT / src, ROOT / dst
        if not t.exists():
            continue
        if s.exists():
            skipped.append(src)
            continue
        s.parent.mkdir(parents=True, exist_ok=True)
        t.rename(s)
        back += 1
    if d.get("depts"):
        lib = load()
        for rid, dept in d["depts"].items():
            if dept in lib["departments"]:
                lib["assign"][rid] = dept
        save(lib)
    LAST_DELETE.unlink(missing_ok=True)
    return {"restored": back, "skipped": skipped, "names": d.get("names", [])}


# ------------------------------------------------------------------ 이름 바꾸기

def rename_recording(rid: str, new: str) -> str:
    """녹화(매뉴얼) 이름을 바꾼다. 폴더·id는 그대로라 매크로·AI 직원·업무 연결은 계속 이어진다.

    events.json·steps.json·업무 개요·매크로의 이름과, 매뉴얼 제목(옛 이름과 같을 때만)을 함께 바꾼다.
    """
    d = _check_rid(rid)
    new = " ".join(str(new or "").split())
    if not new:
        raise LibraryError("새 이름을 입력하세요.")
    if len(new) > 80:
        raise LibraryError("이름은 80자 이내로 입력하세요.")
    ev = read_json(d / "events.json")
    old = ev.get("name", "")
    ev["name"] = new
    _write(d / "events.json", ev)
    if (d / "steps.json").exists():
        s = read_json(d / "steps.json")
        s["recording_name"] = new
        _write(d / "steps.json", s)
    if (d / "overview.json").exists():
        o = read_json(d / "overview.json")
        if o.get("task", {}).get("name") in (old, ""):
            o.setdefault("task", {})["name"] = new
            _write(d / "overview.json", o)
    mp = MACROS_DIR / f"{rid}.json"
    if mp.exists():
        m = read_json(mp)
        m["name"] = new
        _write(mp, m)
    man = MANUALS_DIR / f"{rid}.md"
    if man.exists():
        md = man.read_text(encoding="utf-8")
        if _manual_title(md) == old:
            man.write_text(re.sub(r"^# .+$", lambda _: f"# {new}", md, count=1, flags=re.M), encoding="utf-8")
    return new


def _write(p: Path, obj: dict) -> None:
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


# ------------------------------------------------------------------ 여러 매뉴얼 한꺼번에 찾아 바꾸기

_LINK = re.compile(r"(\]\([^)]*\))")   # 사진·링크 주소는 바꾸지 않는다


def _replace(md: str, find: str, repl: str) -> tuple[str, int]:
    parts = _LINK.split(md)
    n = 0
    for i in range(0, len(parts), 2):   # 짝수 칸 = 주소가 아닌 글
        n += parts[i].count(find)
        parts[i] = parts[i].replace(find, repl)
    return "".join(parts), n


def _snippets(md: str, find: str, repl: str, limit: int = 3) -> list[dict]:
    out = []
    for line in md.splitlines():
        if find in line and not line.lstrip().startswith("!["):
            i = line.index(find)
            a, b = max(0, i - 30), i + len(find) + 30
            before = ("…" if a else "") + line[a:i]
            after = line[i + len(find):b] + ("…" if b < len(line) else "")
            out.append({"before": before, "old": find, "new": repl, "after": after})
            if len(out) >= limit:
                break
    return out


def _check_find(find: str) -> str:
    if not find:
        raise LibraryError("찾을 내용을 입력하세요.")
    if len(find) > MAX_FIND:
        raise LibraryError(f"찾을 내용은 {MAX_FIND}자 이내로 입력하세요.")
    if "\n" in find:
        raise LibraryError("찾을 내용은 한 줄로 입력하세요.")
    return find


def replace_preview(find: str, repl: str, rids: list[str] | None = None) -> list[dict]:
    """바꿀 곳 미리보기: 매뉴얼마다 바뀌는 수와 앞뒤 글 (아직 저장하지 않음)."""
    find = _check_find(find)
    pool = rids if rids else [i["id"] for i in items()["items"]]
    out = []
    for rid in pool:
        _check_rid(rid)
        p = MANUALS_DIR / f"{rid}.md"
        if not p.exists():
            continue
        md = p.read_text(encoding="utf-8")
        _, n = _replace(md, find, repl)
        if n:
            out.append({"id": rid, "name": read_json(RECORDINGS_DIR / rid / "events.json").get("name", rid),
                        "count": n, "snippets": _snippets(md, find, repl)})
    return out


def replace_apply(find: str, repl: str, rids: list[str]) -> dict:
    """고른 매뉴얼에서 바꾼다. 바꾸기 전 내용은 각 매뉴얼의 '이전 버전'으로 보관하고, 묶음 되돌리기 정보를 남긴다."""
    from analyzer.manual import backup_manual
    find = _check_find(find)
    if not rids:
        raise LibraryError("바꿀 매뉴얼을 하나 이상 고르세요.")
    changed, total, undo = [], 0, {}
    for rid in rids:
        _check_rid(rid)
        p = MANUALS_DIR / f"{rid}.md"
        if not p.exists():
            continue
        md = p.read_text(encoding="utf-8")
        new, n = _replace(md, find, repl)
        if not n:
            continue
        bak = backup_manual(rid, "한꺼번에 바꾸기 전")
        p.write_text(new, encoding="utf-8")
        (RECORDINGS_DIR / rid / "manual_edited.json").write_text(
            json.dumps({"edited_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "by": "한꺼번에 바꾸기"}), encoding="utf-8")
        undo[rid] = {"backup": str(bak) if bak else "", "hash": hashlib.sha1(new.encode("utf-8")).hexdigest()}
        changed.append(rid)
        total += n
    LAST_REPLACE.parent.mkdir(exist_ok=True)
    LAST_REPLACE.write_text(json.dumps({"find": find, "replace": repl, "at": time.strftime("%Y-%m-%d %H:%M"),
                                        "manuals": undo}, ensure_ascii=False), encoding="utf-8")
    return {"changed": changed, "count": total}


def last_replace() -> dict | None:
    if not LAST_REPLACE.exists():
        return None
    try:
        d = json.loads(LAST_REPLACE.read_text(encoding="utf-8"))
        return {"find": d["find"], "replace": d["replace"], "at": d["at"], "count": len(d["manuals"])}
    except Exception:
        return None


def replace_undo() -> dict:
    """마지막 '한꺼번에 바꾸기'를 되돌린다. 그 뒤에 따로 고친 매뉴얼은 건드리지 않고 알려 준다."""
    if not LAST_REPLACE.exists():
        raise LibraryError("되돌릴 '한꺼번에 바꾸기'가 없습니다.")
    d = json.loads(LAST_REPLACE.read_text(encoding="utf-8"))
    restored, skipped = [], []
    for rid, info in d["manuals"].items():
        p = MANUALS_DIR / f"{rid}.md"
        bak = Path(info.get("backup") or "")
        if not p.exists() or not bak.exists():
            skipped.append(rid)
            continue
        cur = p.read_text(encoding="utf-8")
        if hashlib.sha1(cur.encode("utf-8")).hexdigest() != info["hash"]:   # 그 뒤에 또 고침 → 덮어쓰지 않음
            skipped.append(rid)
            continue
        p.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
        bak.unlink(missing_ok=True)   # 되돌린 버전은 보관 목록에서 뺀다 (↶ 이전 버전과 같은 규칙)
        restored.append(rid)
    LAST_REPLACE.unlink(missing_ok=True)
    names = lambda ids: [read_json(RECORDINGS_DIR / r / "events.json").get("name", r) for r in ids
                         if (RECORDINGS_DIR / r / "events.json").exists()]
    return {"restored": restored, "skipped": names(skipped)}
