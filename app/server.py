"""관리 화면 서버 (Flask). 브라우저에서 녹화·해석·매뉴얼·매크로 실행·업무 연결을 모두 할 수 있다.

실행: python -m app.server   (또는 start.bat 더블클릭)
주소: http://localhost:8000

- 가상 업무 시스템(포트 5000)이 꺼져 있으면 자동으로 함께 켠다.
- 녹화·해석·매크로 실행 같은 오래 걸리는 작업은 별도 프로세스(작업)로 돌리고,
  화면은 /api/jobs/<id>를 주기적으로 조회해 진행 로그를 보여 준다.
"""
import atexit
import io
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

import markdown
from flask import Flask, abort, jsonify, request, send_file, send_from_directory

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from analyzer.common import MACROS_DIR, MANUALS_DIR, RECORDINGS_DIR, read_json  # noqa: E402
from analyzer.josa import fix_josa  # noqa: E402
import analyzer.llm_client as llm  # noqa: E402  (.env도 여기서 읽힘)
from analyzer.llm_client import model_name  # noqa: E402
from runner.dates import apply_rule  # noqa: E402
from app import staff  # noqa: E402
from runner import login  # noqa: E402
from recorder import privacy  # noqa: E402

PORT = 8000
MOCK_URL = "http://localhost:5000"
RUNS_DIR = ROOT / "runs"
SAMPLES_DIR = ROOT / "samples"      # 함께 들어 있는 가상 엑셀 파일
UPLOADS_DIR = ROOT / "uploads"      # 관리 화면에서 올린 엑셀 파일 (GitHub에 올리지 않음)
EXCEL_EXTS = (".xlsx", ".xlsm", ".xls", ".csv")
FAVORITES_FILE = ROOT / "favorites.json"   # 녹화 대상 사이트 즐겨찾기 (개인 설정, GitHub에 올리지 않음)
DEFAULT_FAVORITES = [
    {"name": "🎓 새솔대학교 통합포털 (가상)", "url": f"{MOCK_URL}/portal/login"},
    {"name": "📈 가나다증권 업무시스템 (가상)", "url": f"{MOCK_URL}/login"},
    {"name": "🧭 가상 시스템 선택 화면", "url": MOCK_URL},
]
PY = sys.executable
CHILD_ENV = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.json.ensure_ascii = False


@app.after_request
def _no_stale_ui(resp):
    """화면 파일은 매번 새것인지 확인하게 한다 (프로그램을 고친 뒤 예전 화면이 남는 문제 방지)."""
    if request.path == "/" or request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-UI-Version"] = _ui_version()
    return resp


def _ui_version() -> str:
    """화면 파일(app.js·style.css·index.html)이 바뀐 시각 — 열려 있는 화면이 예전 것인지 알아내는 데 쓴다."""
    st = Path(app.static_folder)
    return str(max(int((st / f).stat().st_mtime) for f in ("app.js", "style.css", "index.html")))

# ------------------------------------------------------------------ 가상 업무 시스템

_mock_proc: subprocess.Popen | None = None


def mock_alive() -> bool:
    """가상 업무 시스템이 응답하는지."""
    try:
        urllib.request.urlopen(f"{MOCK_URL}/login", timeout=1)
        return True
    except Exception:
        return False


def start_mock() -> None:
    """가상 업무 시스템을 자식 프로세스로 켠다 (이미 켜져 있으면 그대로)."""
    global _mock_proc
    if mock_alive() or (_mock_proc and _mock_proc.poll() is None):
        return
    _mock_proc = subprocess.Popen([PY, "-m", "mock_system.app", "--no-debug"], cwd=ROOT, env=CHILD_ENV,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def uses_mock(macro_path: Path) -> bool:
    """매크로가 시험용 가상 시스템 주소를 쓰는지 (실제 사이트 매크로면 가상 시스템을 켜지 않는다)."""
    try:
        return macro_path.exists() and MOCK_URL in macro_path.read_text(encoding="utf-8")
    except Exception:
        return False


@atexit.register
def _stop_mock() -> None:
    """관리 화면이 꺼질 때 직접 켠 가상 업무 시스템도 끈다."""
    if _mock_proc and _mock_proc.poll() is None:
        _mock_proc.terminate()


# ------------------------------------------------------------------ 백그라운드 작업

_jobs: dict[str, dict] = {}
_job_ids = itertools.count(1)


def _run_job(job: dict, cmd: list[str]) -> None:
    """하위 프로세스를 실행하며 출력 줄을 job['log']에 쌓는다."""
    try:
        # 'AI 연결 설정'을 바꾸면 os.environ이 바뀌므로 작업마다 지금 설정으로 넘긴다
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
        job["pid"] = proc.pid
        for line in proc.stdout:
            line = line.rstrip()
            m = re.match(r"(?:RESULT_JSON|AGENT_JSON|DUTY_JSON)=(.+)", line)
            d = re.match(r"DUTY_DIR=(.+)", line)
            if d:   # 업무 묶음 근무 폴더 (중간 결재 파일을 주고받는 곳)
                job["duty_dir"] = d.group(1).strip()
            elif m:   # 매크로·AI·묶음 근무 결과 파일 위치 (화면 로그에는 안 보이게)
                job["result"] = read_json(Path(m.group(1).strip()))
            elif line.startswith("PAUSED="):   # 매크로가 실패한 단계에서 멈춰 결정을 기다림
                try:
                    job["paused"] = json.loads(line[7:])
                except Exception:
                    job["paused"] = {"step": "?", "cause": "멈춤"}
            elif line.startswith("RESUMED="):
                job["paused"] = None
            elif line:
                job["log"].append(line)
        job["returncode"] = proc.wait()
        job["paused"] = None
        ctl = job.get("meta", {}).get("run_control")
        if ctl:
            Path(ctl).unlink(missing_ok=True)
        job["status"] = "done" if job["returncode"] == 0 else "failed"
    except Exception as e:  # 실행 자체가 안 된 경우
        job["log"].append(f"작업 실행 오류: {e}")
        job["status"] = "failed"
    job["ended"] = time.time()


def start_job(kind: str, cmd: list[str], meta: dict | None = None) -> dict:
    """작업을 시작하고 작업 정보를 돌려준다."""
    jid = str(next(_job_ids))
    job = {"id": jid, "kind": kind, "status": "running", "log": [], "result": None,
           "returncode": None, "started": time.time(), "meta": meta or {}}
    _jobs[jid] = job
    threading.Thread(target=_run_job, args=(job, cmd), daemon=True).start()
    return job


# ------------------------------------------------------------------ 도우미

def rec_dir_of(rid: str) -> Path:
    """녹화 id 검증 후 폴더 경로 (경로 조작 방지)."""
    d = RECORDINGS_DIR / rid
    if "/" in rid or "\\" in rid or ".." in rid or not (d / "events.json").exists():
        abort(404, "녹화를 찾을 수 없습니다")
    return d


def macro_path_of(mid: str) -> Path:
    """매크로 id 검증 후 파일 경로."""
    p = MACROS_DIR / f"{mid}.json"
    if "/" in mid or "\\" in mid or ".." in mid or not p.exists():
        abort(404, "매크로를 찾을 수 없습니다")
    return p


def md_to_html(md: str) -> str:
    """마크다운 → HTML. 매뉴얼의 스크린샷 상대 경로를 /files/ 주소로 바꾼다.

    lazy_ol=False: '5. …'처럼 중간 번호로 시작하는 목록도 그 번호를 유지 (매뉴얼을 조각으로 나눠 보여 줄 때 필요)
    """
    html = markdown.markdown(fix_josa(md), extensions=["tables", "sane_lists"], lazy_ol=False)
    return html.replace('src="../recordings/', 'src="/files/recordings/')


def split_manual(md: str) -> list[str]:
    """매뉴얼을 고칠 수 있는 조각으로 나눈다 (analyzer.manual.split_blocks와 같은 규칙)."""
    from analyzer.manual import split_blocks
    return split_blocks(md)


def manual_history_dir(rid: str) -> Path:
    return RECORDINGS_DIR / rid / "manual_history"


def manual_payload(rid: str) -> dict:
    """매뉴얼 화면용: 전체 HTML + 고칠 수 있는 조각 + 직접 수정 여부 + 이전 버전 수."""
    p = MANUALS_DIR / f"{rid}.md"
    if not p.exists():
        return {"exists": False}
    md = fix_josa(p.read_text(encoding="utf-8"))   # 예전 매뉴얼의 '을(를)'도 편집칸에서 다듬어 보이고, 저장하면 그대로 남음
    hist = sorted(manual_history_dir(rid).glob("*.md")) if manual_history_dir(rid).exists() else []
    blocks = split_manual(md)
    return {"exists": True, "markdown": md, "html": md_to_html(md),
            "blocks": [{"md": b, "html": md_to_html(b)} for b in blocks],
            "edited": (RECORDINGS_DIR / rid / "manual_edited.json").exists(),
            "history": len(hist)}


def excel_installed() -> bool:
    """이 PC에 Microsoft Excel이 설치되어 있는지 (엑셀 녹화·실행에 필요)."""
    try:
        import winreg
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Excel.Application\CurVer"))
        return True
    except Exception:
        return False


def excel_file_of(rel: str) -> Path:
    """samples/, uploads/, 매크로 실행 결과(runs/<실행>/) 안의 엑셀 파일만 허용 (경로 조작 방지)."""
    p = (ROOT / rel).resolve()
    ok_dir = any(p.parent == d.resolve() for d in (SAMPLES_DIR, UPLOADS_DIR)) \
        or p.parent.parent == RUNS_DIR.resolve()
    if not ok_dir or p.suffix.lower() not in EXCEL_EXTS or not p.is_file():
        abort(400, "samples/, uploads/ 폴더 또는 매크로 실행 결과의 엑셀 파일만 쓸 수 있습니다.")
    return p


def rec_summary(d: Path) -> dict:
    """녹화 목록용 요약."""
    ev = read_json(d / "events.json")
    return {
        "id": d.name, "name": ev.get("name", ""), "events": ev.get("event_count", 0),
        "kind": ev.get("kind", "web"), "source": ev.get("source_file") or ev.get("start_url", ""),
        "started_at": ev.get("started_at", ""),
        "interpreted": (d / "steps.json").exists(),
        "macro": (MACROS_DIR / f"{d.name}.json").exists(),
        "manual": (MANUALS_DIR / f"{d.name}.md").exists(),
        "is_eval": d.name.startswith("eval_"),
    }


# ------------------------------------------------------------------ 화면

@app.get("/")
def index():
    """관리 화면 (한 페이지)."""
    html = (Path(app.static_folder) / "index.html").read_text(encoding="utf-8")
    v = _ui_version()   # 화면 파일 주소에 버전을 붙여 예전 파일을 쓰지 않게
    html = html.replace('/static/app.js"', f'/static/app.js?v={v}"').replace('/static/style.css"', f'/static/style.css?v={v}"')
    return html


@app.get("/files/<area>/<path:sub>")
def files(area: str, sub: str):
    """녹화 스크린샷·실행 결과 파일 제공 (recordings, runs 폴더만)."""
    base = {"recordings": RECORDINGS_DIR, "runs": RUNS_DIR}.get(area)
    if base is None:
        abort(404)
    return send_from_directory(base, sub)


# ------------------------------------------------------------------ API: 사용 안내 (실행안내.md)

GUIDE_FILE = ROOT / "실행안내.md"


@app.get("/api/guide")
def guide():
    """실행안내.md를 첫 소개 부분과 '## ' 섹션별로 나눠 HTML로 돌려준다 (시작 화면용)."""
    if not GUIDE_FILE.exists():
        return jsonify(intro="", sections=[])
    md = GUIDE_FILE.read_text(encoding="utf-8")
    parts = re.split(r"(?m)^## ", md)
    intro = re.sub(r"(?m)^# .*\n", "", parts[0]).strip()   # 맨 위 제목은 화면 머리에 따로 보여 줌
    sections = []
    for p in parts[1:]:
        title, _, body = p.partition("\n")
        sections.append({"title": title.strip(), "html": md_to_html(body)})
    return jsonify(intro=md_to_html(intro), sections=sections)


# ------------------------------------------------------------------ API: 상태

@app.get("/api/status")
def status():
    """가상 업무 시스템·AI 키 상태."""
    return jsonify(mock=mock_alive(), mock_url=MOCK_URL, excel=excel_installed(),
                   has_key=llm.is_configured(), model=model_name(),
                   provider=llm.provider_label(), provider_id=llm.provider(), external=llm.is_external())


# ------------------------------------------------------------------ API: 사이트 즐겨찾기

def load_favorites() -> list[dict]:
    """즐겨찾기 목록. 파일이 없으면 가상 시스템 3개가 기본값."""
    if FAVORITES_FILE.exists():
        try:
            data = read_json(FAVORITES_FILE)
            return [f for f in data if isinstance(f, dict) and f.get("url")]
        except Exception:
            pass
    return [dict(f) for f in DEFAULT_FAVORITES]


def save_favorites(items: list[dict]) -> None:
    FAVORITES_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


@app.get("/api/favorites")
def favorites():
    """녹화 대상 사이트 즐겨찾기 목록."""
    return jsonify(load_favorites())


@app.post("/api/favorites")
def favorite_add():
    """즐겨찾기 추가 (같은 주소가 있으면 이름만 바꿈)."""
    body = request.json or {}
    url = str(body.get("url", "")).strip()
    name = str(body.get("name", "")).strip()[:40]
    if not re.match(r"^https?://\S+$", url):
        return jsonify(error="http:// 또는 https:// 로 시작하는 주소를 입력하세요."), 400
    items = load_favorites()
    for f in items:
        if f["url"] == url:
            f["name"] = name or f["name"]
            break
    else:
        items.append({"name": name or url, "url": url})
    save_favorites(items)
    return jsonify(items)


def is_mock_url(url: str) -> bool:
    return url.startswith(MOCK_URL)


def check_site(url: str) -> dict:
    """이 PC에서 사이트에 접속되는지 확인 (응답이 오면 로그인 요구·권한 오류여도 '접속 가능').
    관리 서버는 사용자 PC에서 돌기 때문에, 여기서 되면 사용자 브라우저에서도 사내망 주소에 접속된다."""
    import ssl
    if is_mock_url(url) and not mock_alive():
        return {"url": url, "state": "off", "message": "시험용 가상 시스템 (꺼져 있음 — 열면 자동으로 켜짐)"}
    t = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (work-macro site check)"})
    try:
        with urllib.request.urlopen(req, timeout=4, context=ssl._create_unverified_context()) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code   # 401·403·404여도 서버는 응답함
    except Exception as e:
        reason = getattr(e, "reason", e)
        return {"url": url, "state": "fail", "message": f"접속 안 됨: {str(reason)[:120]} (사내망·VPN·주소를 확인하세요)"}
    ms = round((time.time() - t) * 1000)
    msg = f"접속 가능 · {ms}ms" + ("" if code < 400 else f" (응답 {code} — 로그인·권한이 필요할 수 있음)")
    return {"url": url, "state": "ok", "message": msg, "ms": ms}


@app.post("/api/favorites/check")
def favorite_check():
    """등록한 사이트들의 접속 여부를 한꺼번에 확인 (동시에, 사이트당 최대 4초)."""
    from concurrent.futures import ThreadPoolExecutor
    urls = [f["url"] for f in load_favorites()]
    with ThreadPoolExecutor(max_workers=8) as ex:
        return jsonify(list(ex.map(check_site, urls)))


@app.post("/api/favorites/delete")
def favorite_delete():
    """즐겨찾기 삭제."""
    url = str((request.json or {}).get("url", "")).strip()
    items = [f for f in load_favorites() if f["url"] != url]
    save_favorites(items)
    return jsonify(items)


# ------------------------------------------------------------------ API: 엑셀 파일

@app.get("/api/excel/files")
def excel_files():
    """녹화·실행에 쓸 수 있는 엑셀 파일 (가상 샘플 + 올린 파일)."""
    items = []
    for group, d in (("샘플", SAMPLES_DIR), ("올린 파일", UPLOADS_DIR)):
        if d.exists():
            for p in sorted(d.iterdir()):
                if p.suffix.lower() in EXCEL_EXTS and not p.name.startswith("~$"):
                    items.append({"path": p.relative_to(ROOT).as_posix(), "name": p.name, "group": group,
                                  "size": p.stat().st_size})
    return jsonify(items)


def file_headers(p: Path) -> list[str] | None:
    """엑셀/CSV 파일 첫 시트의 머리글(1행). 읽을 수 없으면 None (Excel 없이 확인하는 용도)."""
    try:
        if p.suffix.lower() == ".csv":
            import csv
            with p.open(encoding="utf-8-sig", errors="replace", newline="") as f:
                return [c.strip() for c in next(csv.reader(f), [])]
        if p.suffix.lower() in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            wb = load_workbook(p, read_only=True, data_only=True)
            try:
                row = next(wb.worksheets[0].iter_rows(min_row=1, max_row=1, values_only=True), ())
                return [str(c).strip() if c is not None else "" for c in row]
            finally:
                wb.close()
    except Exception:
        pass
    return None


@app.get("/api/macros/<mid>/files")
def macro_files(mid: str):
    """엑셀 매크로의 입력 파일 후보 + 녹화 때 파일과 양식(머리글)이 같은지. 같은 양식을 먼저."""
    m = read_json(macro_path_of(mid))
    want: list[str] = []
    for s in m["steps"]:
        if s.get("excel", {}).get("op") == "open":
            sheets = s["excel"].get("sheets", {})
            first = next(iter(sheets.values()), {})
            want = [str(h).strip() for h in first.get("headers", [])]
    items = excel_files().json
    for it in items:
        have = file_headers(ROOT / it["path"])
        it["match"] = None if have is None or not want else have[:len(want)] == want
    items.sort(key=lambda it: {True: 0, None: 1, False: 2}[it["match"]])
    return jsonify(items)


@app.post("/api/excel/upload")
def excel_upload():
    """엑셀 파일 올리기 → uploads/ 에 저장 (같은 이름이 있으면 번호를 붙임)."""
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="파일을 고르세요."), 400
    name = re.sub(r'[\\/:*?"<>|]+', "_", Path(f.filename).name).strip() or "upload.xlsx"
    if Path(name).suffix.lower() not in EXCEL_EXTS:
        return jsonify(error=f"엑셀 파일만 올릴 수 있습니다 ({', '.join(EXCEL_EXTS)})."), 400
    UPLOADS_DIR.mkdir(exist_ok=True)
    dest, i = UPLOADS_DIR / name, 2
    while dest.exists():
        dest, i = UPLOADS_DIR / f"{Path(name).stem} ({i}){Path(name).suffix}", i + 1
    f.save(dest)
    return jsonify(path=dest.relative_to(ROOT).as_posix(), name=dest.name)


@app.post("/api/mock/start")
def mock_start():
    """가상 업무 시스템 켜기."""
    start_mock()
    for _ in range(20):
        if mock_alive():
            return jsonify(ok=True)
        time.sleep(0.3)
    return jsonify(ok=False, error="가상 업무 시스템을 켜지 못했습니다."), 500


# ------------------------------------------------------------------ API: 녹화·해석·매뉴얼

@app.get("/api/recordings")
def recordings():
    """녹화 목록 (최신 먼저)."""
    if not RECORDINGS_DIR.exists():
        return jsonify([])
    dirs = sorted((d for d in RECORDINGS_DIR.iterdir() if (d / "events.json").exists()),
                  key=lambda d: d.stat().st_mtime, reverse=True)
    return jsonify([rec_summary(d) for d in dirs])


@app.get("/api/recordings/<rid>")
def recording_detail(rid: str):
    """녹화 하나의 해석 단계·매크로·질문·답변."""
    d = rec_dir_of(rid)
    out = rec_summary(d)
    out["steps"] = read_json(d / "steps.json") if (d / "steps.json").exists() else None
    if out["steps"]:   # 예전에 만든 해석도 조사 표기를 다듬어 보여 준다
        for s in out["steps"]["steps"]:
            s["description"] = fix_josa(s.get("description", ""))
    out["overview"] = read_json(d / "overview.json") if (d / "overview.json").exists() else None
    mp = MACROS_DIR / f"{rid}.json"
    out["macro_data"] = read_json(mp) if mp.exists() else None
    qs = read_json(d / "questions.json")["questions"] if (d / "questions.json").exists() else []
    ans = {a["id"]: a["answer"] for a in read_json(d / "answers.json")["answers"]} \
        if (d / "answers.json").exists() else {}
    out["questions"] = [{**q, "question": fix_josa(q["question"]), "why": fix_josa(q.get("why", "")),
                         "answer": ans.get(q["id"], "")} for q in qs]
    return jsonify(out)


@app.put("/api/recordings/<rid>/name")
def recording_rename(rid: str):
    """녹화(매뉴얼) 이름 바꾸기 — id·폴더는 그대로라 매크로·AI 직원 연결이 유지된다."""
    from app import library
    try:
        return jsonify(ok=True, name=library.rename_recording(rid, (request.json or {}).get("name", "")))
    except library.LibraryError as e:
        return jsonify(error=str(e)), 400


# ------------------------------------------------------------------ API: 📚 매뉴얼 관리 (부서별)

def _lib_call(fn, *args):
    from app import library
    try:
        return jsonify(fn(*args))
    except library.LibraryError as e:
        return jsonify(error=str(e)), 400


@app.get("/api/library")
def library_items():
    from app import library
    return jsonify({**library.items(request.args.get("q", "")), "last_replace": library.last_replace(),
                    "last_delete": library.last_delete()})


@app.post("/api/library/delete")
def library_delete():
    from app import library
    b = request.json or {}
    return _lib_call(library.delete_items, [str(x) for x in b.get("rids", [])], str(b.get("mode", "manual")))


@app.post("/api/library/delete/undo")
def library_delete_undo():
    from app import library
    return _lib_call(library.undo_delete)


@app.post("/api/library/departments")
def library_dept_add():
    from app import library
    return _lib_call(library.add_dept, (request.json or {}).get("name", ""))


@app.put("/api/library/departments")
def library_dept_rename():
    from app import library
    b = request.json or {}
    return _lib_call(library.rename_dept, str(b.get("old", "")), b.get("new", ""))


@app.delete("/api/library/departments")
def library_dept_delete():
    from app import library
    return _lib_call(library.delete_dept, str((request.json or {}).get("name", "")))


@app.put("/api/library/assign")
def library_assign():
    from app import library
    b = request.json or {}
    return _lib_call(library.assign, [str(x) for x in b.get("rids", [])], str(b.get("dept", "")))


@app.post("/api/library/replace/preview")
def library_replace_preview():
    from app import library
    b = request.json or {}
    return _lib_call(library.replace_preview, str(b.get("find", "")), str(b.get("replace", "")),
                     [str(x) for x in b.get("rids", [])] or None)


@app.post("/api/library/replace/apply")
def library_replace_apply():
    from app import library
    b = request.json or {}
    return _lib_call(library.replace_apply, str(b.get("find", "")), str(b.get("replace", "")),
                     [str(x) for x in b.get("rids", [])])


@app.post("/api/library/replace/undo")
def library_replace_undo():
    from app import library
    return _lib_call(library.replace_undo)


@app.post("/api/recordings/<rid>/answers")
def save_answers(rid: str):
    """판단 기준 질문 답변 저장."""
    from analyzer.questions import save_answers as _save
    rec_dir_of(rid)
    _save(rid, request.json.get("answers", {}))
    return jsonify(ok=True)


@app.get("/api/manuals/<rid>")
def manual(rid: str):
    """매뉴얼 미리보기 (조각별 HTML 포함)."""
    rec_dir_of(rid)
    return jsonify(manual_payload(rid))


@app.put("/api/manuals/<rid>")
def manual_save(rid: str):
    """직접 고친 매뉴얼 저장. 저장 전 내용은 이전 버전으로 보관한다."""
    from analyzer.manual import backup_manual, renumber_steps
    rec_dir_of(rid)
    md = str((request.json or {}).get("markdown", ""))
    if not md.strip():
        return jsonify(error="빈 매뉴얼은 저장할 수 없습니다."), 400
    md = renumber_steps(md)   # 단계를 지우거나 끼워 넣어도 번호가 1,2,3…으로 이어지게
    p = MANUALS_DIR / f"{rid}.md"
    backup_manual(rid, "직접 수정 전")
    p.write_text(md if md.endswith("\n") else md + "\n", encoding="utf-8")
    (RECORDINGS_DIR / rid / "manual_edited.json").write_text(
        json.dumps({"edited_at": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
    return jsonify(manual_payload(rid))


IMAGE_EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
MAX_IMAGE_MB = 10


@app.post("/api/manuals/<rid>/images")
def manual_image_upload(rid: str):
    """매뉴얼에 넣을 이미지 올리기 (끌어다 놓기·파일 선택·붙여넣기).

    recordings/<id>/manual_images/ 에 저장하고, 매뉴얼 마크다운에 쓸 상대 경로를 돌려준다.
    """
    d = rec_dir_of(rid)
    f = request.files.get("file")
    if not f:
        return jsonify(error="이미지 파일이 없습니다."), 400
    ext = Path(f.filename or "").suffix.lower() or {v: k for k, v in IMAGE_EXTS.items()}.get(f.mimetype, "")
    if ext not in IMAGE_EXTS:
        return jsonify(error="PNG, JPG, GIF, WEBP 이미지만 넣을 수 있습니다."), 400
    data = f.read()
    if len(data) > MAX_IMAGE_MB * 1024 * 1024:
        return jsonify(error=f"이미지는 {MAX_IMAGE_MB}MB 이하만 넣을 수 있습니다."), 400
    out = d / "manual_images"
    out.mkdir(exist_ok=True)
    name = f"{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1000) % 1000:03d}{'.jpg' if ext == '.jpeg' else ext}"
    (out / name).write_bytes(data)
    rel = f"../recordings/{rid}/manual_images/{name}"
    return jsonify(path=rel, url=rel.replace("../recordings/", "/files/recordings/"))


# ------------------------------------------------------------------ API: AI 기능 (수정 검토·묻고 답하기·말로 고치기)

def ai_ready() -> bool:
    return llm.is_configured()


@app.post("/api/manuals/<rid>/review")
def manual_review(rid: str):
    """고친 매뉴얼 검토: 코드 검사(항상) + AI 검사(AI를 켰을 때)."""
    from analyzer.review import review
    rec_dir_of(rid)
    body = request.json or {}
    return jsonify(review(rid, str(body.get("markdown", "")), use_ai=bool(body.get("use_ai")) and ai_ready()))


@app.get("/api/manuals/<rid>/chat")
def manual_chat(rid: str):
    """매뉴얼 묻고 답하기 기록."""
    from analyzer.assistant import load_chat
    rec_dir_of(rid)
    return jsonify(load_chat(rid))


@app.post("/api/manuals/<rid>/ask")
def manual_ask(rid: str):
    """매뉴얼에 대한 질문에 AI가 답한다."""
    from analyzer.assistant import ask
    rec_dir_of(rid)
    if not ai_ready():
        return jsonify(error="AI 설정이 없어 쓸 수 없습니다. .env에 AI 키(또는 사내 AI 주소)를 넣으세요."), 400
    q = str((request.json or {}).get("question", "")).strip()
    if not q:
        return jsonify(error="질문을 입력하세요."), 400
    try:
        return jsonify(ask(rid, q[:1000]))
    except Exception as e:
        return jsonify(error=f"AI 답변 실패: {str(e).splitlines()[0][:200]}"), 502


@app.post("/api/manuals/<rid>/chat/clear")
def manual_chat_clear(rid: str):
    from analyzer.assistant import clear_chat
    rec_dir_of(rid)
    clear_chat(rid)
    return jsonify(ok=True)


@app.post("/api/manuals/<rid>/criteria")
def manual_add_criteria(rid: str):
    """답변을 매뉴얼 '판단 기준'에 한 줄 추가 (이전 버전 보관)."""
    from analyzer.assistant import add_criteria
    rec_dir_of(rid)
    text = str((request.json or {}).get("text", "")).strip()
    if not text or not (MANUALS_DIR / f"{rid}.md").exists():
        return jsonify(error="추가할 내용이나 매뉴얼이 없습니다."), 400
    add_criteria(rid, text[:500])
    (RECORDINGS_DIR / rid / "manual_edited.json").write_text(json.dumps({"edited_at": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
    return jsonify(manual_payload(rid))


@app.post("/api/edits/<rid>/<pid>/apply")
def edit_apply(rid: str, pid: str):
    """말로 고치기 변경안 적용 (매크로·매뉴얼 이전 버전 보관)."""
    from analyzer.edit import apply
    rec_dir_of(rid)
    if not re.fullmatch(r"\d{8}_\d{6}", pid):
        abort(404)
    try:
        prop = apply(rid, pid)
    except (ValueError, FileNotFoundError) as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True, summary=prop["summary"])


@app.post("/api/manuals/<rid>/undo")
def manual_undo(rid: str):
    """가장 최근에 보관한 이전 버전으로 되돌린다 (되돌린 버전은 보관 목록에서 뺀다)."""
    rec_dir_of(rid)
    d = manual_history_dir(rid)
    hist = sorted(d.glob("*.md")) if d.exists() else []
    if not hist:
        return jsonify(error="되돌릴 이전 버전이 없습니다."), 400
    last = hist[-1]
    (MANUALS_DIR / f"{rid}.md").write_text(last.read_text(encoding="utf-8"), encoding="utf-8")
    last.unlink()
    return jsonify(manual_payload(rid))


_pdf_lock = threading.Lock()   # PDF는 한 번에 하나씩 만든다 (브라우저를 띄우므로)

PDF_CSS = """
@page { size: A4; margin: 18mm 16mm 20mm; }
* { box-sizing: border-box; }
body { font-family: "Pretendard", "Malgun Gothic", "맑은 고딕", sans-serif; color: #1f2430; font-size: 10.5pt; line-height: 1.7; }
h1 { font-size: 20pt; margin: 0 0 10px; padding-bottom: 8px; border-bottom: 2px solid #4f46e5; }
h2 { font-size: 13.5pt; color: #4f46e5; margin: 22px 0 8px; page-break-after: avoid; }
blockquote { margin: 0 0 10px; padding: 6px 12px; background: #f4f5fb; border-left: 3px solid #4f46e5; color: #555; font-size: 9pt; }
code { background: #f1f2f8; padding: 1px 5px; border-radius: 4px; font-size: 9pt; word-break: break-all; }
ol > li, ul > li { margin-bottom: 6px; }
li { page-break-inside: avoid; }
img { display: block; max-width: 100%; max-height: 105mm; margin: 6px 0 12px; border: 1px solid #dfe3ee; border-radius: 6px; }
table { border-collapse: collapse; width: 100%; font-size: 9.5pt; }
th, td { border: 1px solid #dfe3ee; padding: 4px 8px; text-align: left; }
.cover-meta { color: #777; font-size: 9pt; margin-bottom: 16px; }
"""


def manual_pdf_html(rid: str, md: str) -> tuple[str, str]:
    """PDF용 HTML (스크린샷은 파일 안에 넣어 따로 불러올 필요 없게). (HTML, 제목)"""
    import base64
    import html as htmllib
    # 🔒 반출용: 개인정보 글자는 '홍*동' 모양으로, 사진은 사용자가 칠한 상자로 가린다 (원본은 그대로)
    rdir = rec_dir_of(rid)
    md = privacy.mask_manual(rdir, md)
    boxes = privacy.load_settings(rdir)["boxes"]
    m = re.search(r"(?m)^# (.+)$", md)
    title = m.group(1).strip() if m else rid
    body = markdown.markdown(fix_josa(md), extensions=["tables", "sane_lists"], lazy_ol=False)

    def embed(mt: re.Match) -> str:
        p = (RECORDINGS_DIR / mt.group(1)).resolve()
        if RECORDINGS_DIR.resolve() not in p.parents or not p.exists():
            return 'src=""'
        mime = IMAGE_EXTS.get(p.suffix.lower(), "image/jpeg")
        data = p.read_bytes()
        if boxes.get(mt.group(1)):
            data, mime = privacy.mask_bytes(data, boxes[mt.group(1)]), "image/jpeg"
        return f'src="data:{mime};base64,{base64.b64encode(data).decode()}"'
    body = re.sub(r'src="\.\./recordings/([^"]+)"', embed, body)
    doc = (f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>{htmllib.escape(title)}</title>"
           f"<style>{PDF_CSS}</style></head><body>{body}</body></html>")
    return doc, title


def render_pdf(doc: str) -> bytes:
    """Chromium(녹화에 쓰는 브라우저)으로 HTML을 PDF로 인쇄한다. 화면에 창은 뜨지 않는다."""
    from playwright.sync_api import sync_playwright
    footer = ('<div style="width:100%;font-size:8px;color:#999;text-align:center;font-family:Malgun Gothic,sans-serif">'
              '<span class="pageNumber"></span> / <span class="totalPages"></span></div>')
    with _pdf_lock, sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(doc, wait_until="load")
            return page.pdf(format="A4", print_background=True, display_header_footer=True,
                            header_template="<span></span>", footer_template=footer,
                            margin={"top": "18mm", "bottom": "20mm", "left": "16mm", "right": "16mm"})
        finally:
            browser.close()


@app.get("/api/manuals/<rid>/privacy")
def manual_privacy(rid: str):
    """🔒 반출 전 가리기 확인: 매뉴얼에 쓰인 사진 목록, 저장된 상자, 가릴 글자 후보."""
    rdir = rec_dir_of(rid)
    p = MANUALS_DIR / f"{rid}.md"
    if not p.exists():
        abort(404)
    md = p.read_text(encoding="utf-8")
    st = privacy.load_settings(rdir)
    imgs = list(dict.fromkeys(re.findall(r"\]\(\.\./recordings/([^)\s]+)\)", md)))
    try:
        meta = json.loads((rdir / "events.json").read_text(encoding="utf-8"))
        meta = meta if isinstance(meta, dict) else {}
    except Exception:
        meta = {}
    cands = [c | {"on": c["text"] not in set(st["skip"])} for c in privacy.candidates(rdir, md)]
    return jsonify(images=[{"key": k, "url": f"/files/recordings/{k}"} for k in imgs], boxes=st["boxes"], words=st["words"],
                   candidates=cands, auto_masked=meta.get("pii_masked"), auto_mask=meta.get("pii_mask"))


@app.put("/api/manuals/<rid>/privacy")
def manual_privacy_save(rid: str):
    """가리기 설정 저장 (사진 상자 0~1 비율, 해제한 후보, 더 가릴 낱말)."""
    return jsonify(privacy.save_settings(rec_dir_of(rid), request.json or {}))


@app.get("/api/manuals/<rid>/pdf")
def manual_pdf(rid: str):
    """매뉴얼 PDF 다운로드 (스크린샷 포함, 쪽 번호)."""
    rec_dir_of(rid)
    p = MANUALS_DIR / f"{rid}.md"
    if not p.exists():
        abort(404)
    doc, title = manual_pdf_html(rid, p.read_text(encoding="utf-8"))
    try:
        pdf = render_pdf(doc)
    except Exception as e:
        return jsonify(error=f"PDF를 만들지 못했습니다: {str(e).splitlines()[0]}"), 500
    name = re.sub(r'[\\/:*?"<>|]+', "_", title).strip() or rid
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name=f"{name}_매뉴얼.pdf")


# ------------------------------------------------------------------ API: 부서 매뉴얼 포털 (별도 서비스) 주소

PORTAL_DEFAULT = "http://localhost:8100"


def _portal_url() -> str:
    return (os.getenv("PORTAL_URL") or PORTAL_DEFAULT).strip().rstrip("/")


def _portal_alive(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/api/ping", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


@app.get("/api/portal")
def portal_info():
    url = _portal_url()
    return jsonify(url=url, alive=_portal_alive(url))


@app.post("/api/portal")
def portal_save():
    url = str((request.json or {}).get("url", "")).strip().rstrip("/")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-_:\[\]]+(/[^\s]*)?", url) or len(url) > 200:
        return jsonify(error="포털 주소는 http:// 또는 https:// 로 시작해야 합니다 (예: http://localhost:8100)."), 400
    _write_env({"PORTAL_URL": url})
    os.environ["PORTAL_URL"] = url
    return jsonify(url=url, alive=_portal_alive(url))


# ------------------------------------------------------------------ API: 매크로

@app.get("/api/macros")
def macros():
    """매크로 목록."""
    items = []
    for p in sorted(MACROS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        m = read_json(p)
        items.append({"id": p.stem, "name": m.get("name", ""), "steps": len(m["steps"]),
                      "variables": len(m["variables"]), "kind": m.get("kind", "web"),
                      "file_vars": [v["name"] for v in m["variables"] if v.get("type") == "file"],
                      "is_eval": p.stem.startswith("eval_")})
    return jsonify(items)


@app.get("/api/macros/<mid>")
def macro_detail(mid: str):
    """매크로 내용 + 오늘 기준 변수 기본값."""
    m = read_json(macro_path_of(mid))
    for s in m["steps"]:
        s["description"] = fix_josa(s.get("description", ""))
    for v in m["variables"]:
        v["description"] = fix_josa(v.get("description", ""))
        v["secret"] = "비밀번호" in v["name"] or v["recorded_value"] == "***"
        if v.get("type") == "login":   # 로그인 정보: 저장돼 있으면 입력 없이 근무
            v["default"], v["saved"] = "", login.has_cred(v["domain"])
            continue
        v["default"] = apply_rule(v["default_rule"], v["recorded_value"])
    from app import macro_edit
    m["history"] = macro_edit.history_count(mid)
    m["rule_options"] = macro_edit.rule_options()
    return jsonify(m)


@app.get("/api/manuals/<rid>/criteria-items")
def criteria_items(rid: str):
    """📋 판단 기준 목록 + 연결할 수 있는 매크로 단계."""
    from app import criteria
    try:
        return jsonify(criteria.load(rid))
    except criteria.CriteriaError as e:
        return jsonify(error=str(e)), 400


@app.put("/api/manuals/<rid>/criteria-items")
def criteria_items_save(rid: str):
    """판단 기준 저장 → 연결한 매크로 단계에 반영 → 매뉴얼 '처리 순서'·'판단 기준'을 맞춤."""
    from app import criteria
    try:
        r = criteria.save(rid, (request.json or {}).get("items", []))
    except criteria.CriteriaError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True, **r, manual=manual_payload(rid))


@app.put("/api/macros/<mid>")
def macro_save_edit(mid: str):
    """✏️ 매크로 고치기 저장 (AI 없이 직접). 고치기 전 매크로는 보관."""
    from app import macro_edit
    try:
        return jsonify(ok=True, **macro_edit.apply_edit(mid, request.json or {}))
    except macro_edit.EditError as e:
        return jsonify(error=str(e)), 400


@app.get("/api/macros/<mid>/vars")
def macro_vars(mid: str):
    """🔧 변수 고치기 화면: 변수/고정을 정할 수 있는 단계 + 지금 구성."""
    from app import macro_edit, var_edit
    try:
        return jsonify(var_edit.view(mid))
    except macro_edit.EditError as e:
        return jsonify(error=str(e)), 400


@app.put("/api/macros/<mid>/vars")
def macro_vars_save(mid: str):
    """변수 구성 저장 (직접 고치기 또는 AI 변경안 적용). 저장 전 매크로는 보관."""
    from app import macro_edit, var_edit
    b = request.json or {}
    try:
        return jsonify(ok=True, **var_edit.apply(mid, b.get("plan") or {}, b.get("note", "")))
    except macro_edit.EditError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/macros/<mid>/vars/ai")
def macro_vars_ai(mid: str):
    """💬 AI에게 말해서 변수 고치기: 변경안만 만든다 (저장은 확인 후 PUT)."""
    from analyzer.llm_client import LLMError
    from app import macro_edit, var_edit
    try:
        return jsonify(var_edit.ai_propose(mid, (request.json or {}).get("request", "")))
    except macro_edit.EditError as e:
        return jsonify(error=str(e)), 400
    except LLMError as e:
        return jsonify(error=f"AI 연결 문제로 변경안을 만들지 못했습니다: {e} — '✏️ 직접 고치기'로 고칠 수 있습니다."), 503


@app.post("/api/macros/<mid>/undo")
def macro_undo(mid: str):
    from app import macro_edit
    try:
        macro_edit.undo(mid)
        return jsonify(ok=True)
    except macro_edit.EditError as e:
        return jsonify(error=str(e)), 400


# ------------------------------------------------------------------ API: AI 직원 현황판

def _staff_view(s: dict) -> dict:
    s = staff.sync(s, _jobs)
    a = staff.stats(s)["all"]
    return {k: v for k, v in s.items() if k != "history"} | {"history": s.get("history", [])[:5],
                                                               "history_count": len(s.get("history", [])),
                                                               "rate": a["rate"], "runs": a["runs"]}


def _secret_names(m: dict) -> set[str]:
    return {v["name"] for v in m["variables"]
            if "비밀번호" in v["name"] or v["recorded_value"] == "***" or v.get("type") == "login"}


def _macro_exists(mid: str) -> bool:
    return bool(re.fullmatch(r"[^/\\]+", str(mid))) and ".." not in str(mid) and (MACROS_DIR / f"{mid}.json").exists()


_staff_lock = threading.Lock()


def _macro_resources(m: dict) -> set[str]:
    """매크로 하나가 동시에 쓰면 안 되는 자원: Excel(한 번에 하나) · 창 매크로는 그 프로그램(프로그램마다 하나)
    · AI가 만든 웹 업무의 사이트 저장 공간(사이트마다 하나).
    창 매크로의 실제 마우스·키보드 단계는 실행기(runner.window_macro.input_turn)가 단계마다 차례를 지킨다."""
    if m.get("kind") == "excel":
        return {"excel"}
    if m.get("kind") == "window":
        return {"app:" + (m.get("app") or "?").lower()}
    if m.get("source") == "agent" and login.needs_profile(m):   # 로그인 저장 공간을 쓰는 업무만 (공개 화면은 동시에)
        return {"site:" + login.domain_of(m.get("start_url") or "")}
    return set()


def _resource_label(r: str) -> str:
    return ("Excel" if r == "excel" else f"{r.removeprefix('app:')} 프로그램" if r.startswith("app:")
            else r.removeprefix("site:") + " 사이트")


def _duty_resources(duty: dict) -> set[str]:
    """업무 묶음이 쓰는 자원 (개별 업무 매크로들의 합)."""
    res = set()
    for st in duty["steps"]:
        if st["type"] != "run":
            continue
        try:
            res |= _macro_resources(read_json(macro_path_of(st["macro"])))
        except Exception:
            continue
    return res


def _busy_resources(exclude: str = "") -> dict[str, str]:
    """지금 쓰이고 있는 자원 → 누가 (근무 중인 직원 이름 또는 '직접 실행')."""
    out = {}
    for x in staff.all_staff():
        if x["id"] == exclude or x["status"] not in ("working", "asking", "approved"):
            continue
        for r in (x.get("task") or {}).get("resources", []):
            out[r] = x["name"] + " 직원"
    for j in list(_jobs.values()):   # 사용자가 직접 실행한 매크로·말로 고치기 시험 실행·업무 연결
        if j["status"] == "running":
            for r in j.get("meta", {}).get("resources", []):
                out.setdefault(r, "직접 실행한 매크로")
    return out


def _resource_clash(need: set[str]) -> str:
    """need 중 이미 쓰이는 자원 설명 (없으면 '')."""
    busy = _busy_resources()
    return ", ".join(f"{_resource_label(r)}({busy[r]} 사용 중)" for r in sorted(need) if r in busy)


def _start_staff(sid: str) -> dict:
    """근무 시작 — 다른 직원이 같은 자원(Excel·같은 사이트)을 쓰고 있으면 순서를 기다리게 한다 (🚦 줄 세우기)."""
    with _staff_lock:
        s = staff.load(sid)
        duty = staff.duty_of(s, s["task"]["duty"])
        need = _duty_resources(duty)
        busy = _busy_resources(exclude=sid)
        clash = [f"{_resource_label(r)}({busy[r]} 사용 중)" for r in sorted(need) if r in busy]
        if clash:
            return staff.mark_queued(sid, ", ".join(clash))
        s["task"]["resources"] = sorted(need)
        staff.save(s)
        return _launch_staff(sid)


def _launch_staff(sid: str) -> dict:
    """결재가 끝난 업무 묶음을 실제로 시작 (runner.duty, 숨김 실행). 값·묶음은 임시 파일로 넘긴다 (실행기가 읽고 지움)."""
    s = staff.load(sid)
    duty = staff.duty_of(s, s["task"]["duty"])
    macros = [read_json(macro_path_of(st["macro"])) for st in duty["steps"] if st["type"] == "run"]
    if any(m.get("kind") == "excel" for m in macros) and not excel_installed():
        raise staff.StaffError("이 PC에 Microsoft Excel이 없어 엑셀 업무를 할 수 없습니다.")
    if any(uses_mock(macro_path_of(st["macro"])) for st in duty["steps"] if st["type"] == "run"):
        start_mock()
    RUNS_DIR.mkdir(exist_ok=True)
    stamp = int(time.time() * 1000)
    dfile, vfile = RUNS_DIR / f"_duty_{stamp}.json", RUNS_DIR / f"_duty_values_{stamp}.json"
    dfile.write_text(json.dumps(duty, ensure_ascii=False), encoding="utf-8")
    vfile.write_text(json.dumps(staff.values_for_run(sid), ensure_ascii=False), encoding="utf-8")
    cmd = [PY, "-m", "runner.duty", "--duty-file", str(dfile), "--values-file", str(vfile)]
    if s.get("ask_each_time"):
        cmd.append("--ask-each-time")
    job = start_job("duty", cmd, {"staff": sid, "duty": duty["id"]})
    return staff.mark_started(sid, job["id"])


@app.errorhandler(staff.StaffError)
def staff_error(e):
    return jsonify(error=str(e)), 400


@app.get("/api/staff")
def staff_list():
    """직원 목록과 현황 요약."""
    items = [_staff_view(s) for s in staff.all_staff()]
    count = lambda *st: sum(1 for s in items if s["status"] in st)   # noqa: E731
    return jsonify(staff=items, avatars=staff.AVATARS,
                   summary={"total": len(items), "working": count("working"), "pending": count("pending", "asking"),
                            "attention": count("stopped", "failed", "partial"), "done": count("done")})


def _duty_from_body(b: dict) -> dict:
    """요청의 업무 묶음 (또는 매크로 하나) → 검사한 업무 묶음."""
    if b.get("duty"):
        return staff.check_duty(b["duty"], _macro_exists)
    m = read_json(macro_path_of(str(b.get("macro", ""))))
    m["id"] = str(b["macro"])
    return staff.single_duty(m, str(b.get("duty_name") or ""))


@app.post("/api/staff")
def staff_hire():
    """직원 고용: 업무 묶음 하나(또는 매크로 하나 = 개별 업무 1개짜리 묶음)를 맡겨 고용."""
    b = request.json or {}
    s = staff.hire(b.get("name", ""), b.get("avatar", ""), b.get("role", ""), _duty_from_body(b),
                   b.get("confirm_daily", True), b.get("ask_each_time", False))
    return jsonify(_staff_view(s))


@app.post("/api/staff/<sid>/duties")
def staff_duty_add(sid: str):
    """담당 업무 묶음 추가."""
    return jsonify(_staff_view(staff.add_duty(sid, _duty_from_body(request.json or {}))))


@app.put("/api/staff/<sid>/duties/<did>")
def staff_duty_update(sid: str, did: str):
    """담당 업무 묶음 고치기 (단계가 바뀌면 다시 첫 근무 결재)."""
    return jsonify(_staff_view(staff.update_duty(sid, did, staff.check_duty((request.json or {}).get("duty") or {}, _macro_exists))))


@app.delete("/api/staff/<sid>/duties/<did>")
def staff_duty_remove(sid: str, did: str):
    return jsonify(_staff_view(staff.remove_duty(sid, did)))


@app.get("/api/staff/<sid>/duties/<did>/form")
def staff_duty_form(sid: str, did: str):
    """업무 지시 창: 묶음의 개별 업무마다 정할 값 (앞 단계 결과로 채워지는 입력 파일은 빼고)."""
    s = staff.load(sid)
    duty = staff.duty_of(s, did)
    out = []
    for st in duty["steps"]:
        if st["type"] != "run":
            continue
        m = macro_detail(st["macro"]).get_json()
        vars_ = [v for v in m["variables"] if not (st.get("input_from") and v.get("type") == "file")]
        files = []
        if any(v.get("type") == "file" for v in vars_):
            files = macro_files(st["macro"]).get_json()
        out.append({"step": st["id"], "name": st["name"], "macro": st["macro"], "kind": m.get("kind", "web"),
                    "steps": len(m["steps"]), "variables": vars_, "files": files})
    return jsonify(duty=duty, runs=out)


@app.get("/api/staff/<sid>")
def staff_detail(sid: str):
    """직원 한 명 (업무 기록 전체 포함)."""
    s = staff.sync(staff.load(sid), _jobs)
    return jsonify(s | {"stats": staff.stats(s)})


@app.post("/api/staff/<sid>/settings")
def staff_settings(sid: str):
    return jsonify(_staff_view(staff.update_settings(sid, request.json or {})))


@app.post("/api/staff/<sid>/fire")
def staff_fire(sid: str):
    """해고: 직원만 빠지고 업무 기록(녹화·매뉴얼·매크로)은 보관."""
    s = staff.fire(sid)
    return jsonify(ok=True, name=s["name"])


@app.post("/api/staff/<sid>/assign")
def staff_assign(sid: str):
    """업무 지시: {duty, values: {단계 id: {변수: 값}}, note, save_login}.
    결재가 필요 없는 묶음(검증 완료 + 매일 묻지 않음)은 바로 근무 시작."""
    b = request.json or {}
    s = staff.load(sid)
    did = str(b.get("duty") or (s["duties"][0]["id"] if s["duties"] else ""))
    duty = staff.duty_of(s, did)
    given = b.get("values") or {}
    values, secrets, shown = {}, {}, {}
    for st in duty["steps"]:
        if st["type"] != "run":
            continue
        m = read_json(macro_path_of(st["macro"]))
        vals = {str(k): str(v) for k, v in (given.get(st["id"]) or {}).items()}
        need = [v for v in m["variables"] if not (st.get("input_from") and v.get("type") == "file")]
        lvars = [v for v in need if v.get("type") == "login"]
        if lvars:
            dom = lvars[0]["domain"]
            user, pw = vals.get("아이디", "").strip(), vals.get("비밀번호", "")
            if b.get("save_login") and user and pw:   # 'Windows 자격 증명 관리자에 저장'을 고른 경우
                login.save_cred(dom, user, pw)
            if login.has_cred(dom) and not (user and pw and not b.get("save_login")):
                for v in lvars:   # 저장된 값은 실행기가 직접 꺼내 쓴다 (화면·기록에 남기지 않음)
                    vals.pop(v["name"], None)
                need = [v for v in need if v.get("type") != "login"]
        missing = [v["name"] for v in need if not vals.get(v["name"], "").strip()]
        if missing:
            raise staff.StaffError(f"'{st['name']}' 값을 입력하세요: {', '.join(missing)}")
        sec = _secret_names(m)
        values[st["id"]] = {k: v for k, v in vals.items() if k not in sec}
        secrets[st["id"]] = {k: v for k, v in vals.items() if k in sec}
        for k, v in vals.items():
            shown[f"{st['name']} · {k}" if len([x for x in duty['steps'] if x['type'] == 'run']) > 1 else k] = "***" if k in sec else v
    s, start_now = staff.assign(sid, did, values, shown, secrets, b.get("note", ""))
    if start_now:
        s = _start_staff(sid)
    return jsonify(_staff_view(s))


@app.post("/api/staff/<sid>/interpret")
def staff_interpret(sid: str):
    """말로 업무 지시: 팀장의 말 → 업무 묶음·값 (지시 창에 미리 채움, 결재는 팀장이 올림)."""
    from analyzer import assign_nl
    text = str((request.json or {}).get("text", "")).strip()
    if len(text) < 2:
        raise staff.StaffError("무엇을 시킬지 말해 주세요.")
    if not ai_ready():
        raise staff.StaffError("AI가 연결되어 있지 않아 말로 지시할 수 없습니다. 📋 지시 버튼으로 값을 직접 넣어 주세요.")
    s = staff.load(sid)
    if not s["duties"]:
        raise staff.StaffError("이 직원은 맡은 업무 묶음이 없습니다.")
    forms = [staff_duty_form(sid, d["id"]).get_json() for d in s["duties"]]
    try:
        return jsonify(assign_nl.interpret(s["name"], text, forms))
    except llm.LLMError as e:
        raise staff.StaffError(f"AI가 답하지 못했습니다: {str(e).splitlines()[0][:200]}")


@app.put("/api/staff/<sid>/duties/<did>/schedule")
def staff_duty_schedule(sid: str, did: str):
    """⏰ 예약 근무 설정 (매일·평일·매주·매달 + 시각). 관리 프로그램이 켜져 있을 때 그 시각에 근무 지시를 냄."""
    return jsonify(_staff_view(staff.set_schedule(sid, did, (request.json or {}).get("schedule") or {})))


@app.put("/api/staff/<sid>/duties/<did>/after")
def staff_duty_after(sid: str, did: str):
    """🔗 앞 직원이 끝나면 이어서 근무: {on, staff: [직원 id]} — 고른 직원들이 모두 근무를 마치면 이 묶음을 지시."""
    return jsonify(_staff_view(staff.set_after(sid, did, (request.json or {}).get("after") or {})))


@app.post("/api/staff/<sid>/auto-assign")
def staff_auto_assign(sid: str):
    """다른 직원의 근무(📥 결과 받기)가 요청: 이 직원의 업무 묶음을 기본값으로 지금 지시. 이미 근무·대기 중이면 그대로."""
    b = request.json or {}
    s = staff.sync(staff.load(sid), _jobs)
    if s["status"] in ("working", "asking", "pending", "queued", "approved"):
        return jsonify(message="이미 근무 중이거나 대기 중이라 끝나기를 기다립니다.")
    did = str(b.get("duty") or "") or (s["duties"][0]["id"] if s["duties"] else "")
    d = next((x for x in s["duties"] if x["id"] == did), None)
    if not d:
        return jsonify(error="그 업무 묶음이 없습니다."), 400
    try:
        return jsonify(message=_auto_assign(s, d, str(b.get("why") or "📥 결과 요청")[:60]))
    except staff.StaffError as e:
        return jsonify(error=str(e)), 400


def _auto_assign(s: dict, duty: dict, why: str = "") -> str:
    """예약 시각이 된 업무 묶음을 기본값으로 지시 (결재 방식은 직원 설정대로). 결과 문장을 돌려줌."""
    form = staff_duty_form(s["id"], duty["id"]).get_json()
    values, shown = {}, {}
    for r in form["runs"]:
        vals = {}
        for v in r["variables"]:
            if v.get("type") == "login":
                if not v.get("saved"):
                    return f"'{r['name']}'의 로그인 정보가 저장되어 있지 않아 자동 근무를 시작하지 못했습니다."
                continue
            if v.get("secret"):
                return f"'{r['name']}'에 매번 입력하는 값({v['name']})이 있어 자동 근무를 시작하지 못했습니다."
            if not str(v.get("default") or "").strip():
                return f"'{r['name']}'의 '{v['name']}' 값을 정할 수 없어 자동 근무를 시작하지 못했습니다."
            vals[v["name"]] = str(v["default"])
            shown[v["name"]] = str(v["default"])
        values[r["step"]] = vals
    sc = duty.get("schedule") or {}
    note = why or f"⏰ 예약 근무 ({staff.schedule_text(sc)})"
    _, start_now = staff.assign(s["id"], duty["id"], values, shown, {}, note, by="예약" if not why else "이어서")
    if start_now:
        _start_staff(s["id"])
        return "근무를 시작했습니다."
    return "근무 결재를 올렸습니다."


def _scheduler_loop() -> None:
    """30초마다: ① 예약 시각이 된 업무 묶음 지시 ①-2 앞 직원들이 끝난 묶음 이어서 지시 ② 순서를 기다리는 직원 중 자원이 빈 사람 시작."""
    while True:
        try:
            now = datetime.now()
            everyone = {x["id"]: staff.sync(x, _jobs) for x in staff.all_staff()}
            for s in everyone.values():
                if s["status"] in ("working", "asking", "pending", "queued", "approved"):
                    continue
                for d in s["duties"]:
                    if staff.after_due(d, everyone):   # 🔗 앞 직원들이 모두 근무를 마침
                        names = ", ".join(everyone[x]["name"] for x in d["after"]["staff"] if x in everyone)
                        staff.mark_after_done(s["id"], d["id"])
                        try:
                            msg = _auto_assign(s, d, f"🔗 {names} 근무가 끝나 이어서")
                        except Exception as e:
                            msg = f"이어서 근무 오류: {str(e)[:120]}"
                        if "못했습니다" in msg or "오류" in msg:
                            x = staff.load(s["id"])
                            x["task"] = {"duty_name": d["name"], "note": "🔗 이어서 근무"}
                            staff._add_history(x, "failed", msg, {})
                            x["task"], x["status"] = None, "failed"
                            staff.save(x)
                        print(f"[이어서] {s['name']} · {d['name']}: {msg}", flush=True)
                        break
                    if staff.is_due(d.get("schedule") or {}, now):
                        try:
                            msg = _auto_assign(s, d)
                        except Exception as e:
                            msg = f"예약 근무 오류: {str(e)[:120]}"
                        staff.mark_schedule_done(s["id"], d["id"])
                        if "못했습니다" in msg or "오류" in msg:
                            x = staff.load(s["id"])
                            x["task"] = {"duty_name": d["name"], "note": "⏰ 예약 근무"}
                            staff._add_history(x, "failed", msg, {})
                            x["task"], x["status"] = None, "failed"
                            staff.save(x)
                        print(f"[예약] {s['name']} · {d['name']}: {msg}", flush=True)
                        break   # 한 직원은 한 번에 한 묶음
            queued = sorted((x for x in staff.all_staff() if x["status"] == "queued"),
                            key=lambda x: (x.get("task") or {}).get("queued_at", ""))
            for x in queued:
                _start_staff(x["id"])   # 아직 자원이 바쁘면 다시 줄에 남음
        except Exception as e:
            print(f"[예약] 확인 중 오류: {e}", flush=True)
        time.sleep(30)


@app.post("/api/staff/<sid>/answer")
def staff_answer(sid: str):
    """근무 중 결재에 답하기 (개별 업무 실패 → 계속?, 팀장 확인 단계, 데이터 변경 단계)."""
    b = request.json or {}
    s = staff.sync(staff.load(sid), _jobs)
    if s["status"] != "asking" or not s.get("approval"):
        raise staff.StaffError("지금 답할 결재가 없습니다.")
    job = _jobs.get(s["task"].get("job")) or {}
    ddir = job.get("duty_dir")
    if not ddir:
        raise staff.StaffError("근무 폴더를 찾지 못했습니다.")
    (Path(ddir) / "answer.json").write_text(json.dumps({"choice": str(b.get("choice", "")), "note": str(b.get("note", ""))[:200]},
                                                       ensure_ascii=False), encoding="utf-8")
    return jsonify(ok=True)


@app.post("/api/staff/<sid>/approve")
def staff_approve(sid: str):
    """팀장 승인 → 근무 시작."""
    if staff.load(sid)["status"] != "pending":
        raise staff.StaffError("결재 대기 중인 업무가 없습니다.")
    return jsonify(_staff_view(_start_staff(sid)))


@app.post("/api/staff/<sid>/reject")
def staff_reject(sid: str):
    return jsonify(_staff_view(staff.reject(sid, str((request.json or {}).get("reason", ""))[:100])))


@app.post("/api/talk/clarify")
def talk_clarify():
    """말로 고용 ①: 업무 설명에서 애매한 부분만 되묻기."""
    b = request.json or {}
    goal, url = str(b.get("goal", "")).strip(), str(b.get("url", "")).strip()
    if len(goal) < 5 or not re.match(r"^https?://\S+$", url):
        raise staff.StaffError("업무 설명과 http(s):// 로 시작하는 시작 사이트 주소를 넣어 주세요.")
    if not ai_ready():
        raise staff.StaffError("말로 고용하기는 AI가 필요합니다. .env에 AI 키(또는 사내 AI 주소)를 넣으세요.")
    from analyzer import talk
    try:
        return jsonify(talk.clarify(goal[:3000], url))
    except llm.LLMError as e:
        raise staff.StaffError(f"AI가 답하지 못했습니다: {str(e).splitlines()[0][:200]}")


@app.post("/api/talk/plan")
def talk_plan():
    """말로 고용 ②: 답을 합쳐 결재용 계획 + AI 직원 지시문."""
    b = request.json or {}
    from analyzer import talk
    try:
        return jsonify(talk.make_plan(str(b.get("goal", ""))[:3000], str(b.get("url", "")),
                                      [a for a in (b.get("answers") or []) if isinstance(a, dict)]))
    except llm.LLMError as e:
        raise staff.StaffError(f"AI가 답하지 못했습니다: {str(e).splitlines()[0][:200]}")


@app.post("/api/talk/hire")
def talk_hire():
    """말로 고용 ③: 첫 근무 결과를 팀장이 확인 → 매크로·매뉴얼 저장 + 검증 완료 직원으로 고용."""
    from analyzer import talk
    from runner.agent import save_macro
    b = request.json or {}
    rd = Path(str(b.get("run_dir", ""))).resolve()
    if RUNS_DIR.resolve() not in rd.parents or not (rd / "agent_result.json").exists():
        raise staff.StaffError("첫 근무 기록을 찾지 못했습니다.")
    out = read_json(rd / "agent_result.json")
    if out.get("status") != "done" or not out.get("steps"):
        raise staff.StaffError("첫 근무가 끝까지 성공하지 않아 고용할 수 없습니다. 설명을 보완해 다시 시도하세요.")
    plan = b.get("plan") or {}
    title = str(plan.get("title") or b.get("name") or "새 업무").strip()[:30]
    path = save_macro(out, title)
    m = read_json(path)
    MANUALS_DIR.mkdir(exist_ok=True)
    (MANUALS_DIR / f"{m['id']}.md").write_text(talk.manual_md(title, plan, out), encoding="utf-8")
    duty = staff.single_duty(m, title, source="talk")
    duty["verified"] = True   # 팀장이 첫 근무 결과를 확인하고 고용
    duty["goal"] = plan.get("goal", out.get("goal", ""))
    s = staff.hire(b.get("name", ""), b.get("avatar", ""), b.get("role", "") or title, duty,
                   b.get("confirm_daily", True), b.get("ask_each_time", False))
    s["task"] = {"duty_name": title, "note": "첫 근무 (교육)", "plan": {"values": {}}}
    staff._add_history(s, "done", "말로 받은 업무를 직접 해 보고 팀장 확인을 받아 고용되었습니다.",
                       {"run": rd.name, "files": [f"{rd.name}/{f}" for f in out.get("outputs", [])]})
    s["task"] = None
    staff.save(s)
    return jsonify(_staff_view(s))


# ------------------------------------------------------------------ API: AI 연결 설정 + AI 상태판

ENV_FILE = ROOT / ".env"
KEY_VAR = {"gemini": "LLM_API_KEY", "claude": "ANTHROPIC_API_KEY", "openai": "LLM_OPENAI_API_KEY"}   # 내 PC AI는 키 없음
PROVIDER_INFO = [
    {"id": "gemini", "label": "Google Gemini", "note": "무료 등급 있음 · 외부 서비스", "paid": False, "external": True},
    {"id": "claude", "label": "Anthropic Claude", "note": "쓴 만큼 과금 · 외부 서비스", "paid": True, "external": True},
    {"id": "openai", "label": "사내 AI (OpenAI 호환)", "note": "회사 내부 서버 · 내부 정보에 사용", "paid": False, "external": False},
    {"id": "ollama", "label": "내 PC AI (Ollama)", "note": "키·요금 없음 · PC 밖으로 안 나감", "paid": False, "external": False},
]


def _write_env(values: dict[str, str]) -> None:
    """.env의 해당 줄만 바꾸고(없으면 끝에 추가) 주석·다른 줄은 그대로 둔다."""
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    left = dict(values)
    out = []
    for line in lines:
        m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)\s*=", line)
        if m and m.group(1) in left:
            out.append(f"{m.group(1)}={left.pop(m.group(1))}")
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in left.items()]
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")


def _mask(key: str) -> str:
    return "" if not key else (key[:4] + "…" + key[-4:] if len(key) > 10 else "설정됨")


@app.get("/api/ai/settings")
def ai_settings():
    """AI 연결 설정(키는 가려서) + 상태판(모델별 쉬는 시간, 오늘 호출 수)."""
    return jsonify(
        provider=llm.provider(), providers=PROVIDER_INFO,
        keys={p: _mask(llm.api_key(p)) for p in llm.PROVIDERS},
        model=llm.model_name(), fallback=llm.fallback_model_name(), defaults={p: llm.default_model(p) for p in llm.PROVIDERS},
        known=llm.KNOWN_MODELS, base_url=os.getenv("LLM_BASE_URL", ""),
        ollama_url=os.getenv("OLLAMA_BASE_URL", "") or llm.OLLAMA_DEFAULT_URL, ollama_recommended=llm.OLLAMA_RECOMMENDED,
        send_images=llm._flag("LLM_SEND_IMAGES", True), verify_ssl=llm._flag("LLM_VERIFY_SSL", True),
        effort=os.getenv("LLM_EFFORT", ""), configured=llm.is_configured(),
        status=llm.model_status(), usage=llm.usage_today(), last_model=llm.last_model())


@app.post("/api/ai/settings")
def ai_settings_save():
    """AI 연결 설정 저장 (.env) → 바로 적용 (서버를 다시 켜지 않아도 됨)."""
    b = request.json or {}
    p = str(b.get("provider", "")).strip()
    if p not in llm.PROVIDERS:
        raise staff.StaffError("연결 방식을 골라 주세요.")
    model = str(b.get("model", "")).strip()
    if model and not re.fullmatch(r"[A-Za-z0-9._:/@-]{1,100}", model):
        raise staff.StaffError("모델 이름에 쓸 수 없는 글자가 있습니다.")
    fb = ",".join(x.strip() for x in str(b.get("fallback", "")).split(",") if re.fullmatch(r"[A-Za-z0-9._:/@-]{1,100}", x.strip()))
    vals = {"LLM_PROVIDER": p, "LLM_MODEL": model or llm.default_model(p), "LLM_FALLBACK_MODEL": fb,
            "LLM_SEND_IMAGES": "true" if b.get("send_images", True) else "false",
            "LLM_VERIFY_SSL": "true" if b.get("verify_ssl", True) else "false",
            "LLM_EFFORT": str(b.get("effort") or "") if b.get("effort") in ("", None, "low", "medium", "high") else ""}
    if p == "openai":
        url = str(b.get("base_url", "")).strip()
        if not re.match(r"^https?://\S+$", url):
            raise staff.StaffError("사내 AI 주소를 http(s):// 로 시작하게 넣어 주세요 (예: https://ai.사내도메인/v1).")
        vals["LLM_BASE_URL"] = url
    if p == "ollama":
        url = str(b.get("base_url", "")).strip() or llm.OLLAMA_DEFAULT_URL
        if not re.match(r"^https?://\S+$", url):
            raise staff.StaffError("Ollama 주소를 http:// 로 시작하게 넣어 주세요 (기본: http://localhost:11434/v1).")
        vals["OLLAMA_BASE_URL"] = url
        if not model:
            raise staff.StaffError("내 PC AI는 쓸 모델을 골라 주세요 (받아 둔 모델 중 하나).")
    key = str(b.get("key", "")).strip()
    if key and p in KEY_VAR:   # 새로 넣은 키만 저장 (빈칸이면 지금 키 그대로)
        if re.search(r"\s", key):
            raise staff.StaffError("API 키에 공백이 들어 있습니다.")
        vals[KEY_VAR[p]] = key
    _write_env(vals)
    os.environ.update(vals)
    llm.reload_config()
    return jsonify(ok=True, provider=llm.provider_label(), model=llm.model_name(), configured=llm.is_configured())


@app.get("/api/ai/ollama")
def ai_ollama():
    """내 PC AI(Ollama): 켜져 있는지·버전·받아 둔 모델 (설치는 하지 않음). 주소는 저장된 설정(기본 localhost:11434)."""
    return jsonify(llm.ollama_info(force=True))


@app.post("/api/ai/models")
def ai_models():
    """저장된 설정으로 쓸 수 있는 모델 목록 (키가 없거나 실패하면 기본 목록)."""
    try:
        return jsonify(models=llm.list_models(), live=True)
    except Exception as e:
        return jsonify(models=llm.KNOWN_MODELS.get(llm.provider(), []), live=False, error=str(e).splitlines()[0][:200])


@app.post("/api/ai/test")
def ai_test():
    """연결 확인: 아주 짧은 질문 하나 (Claude는 아주 적은 요금이 듭니다)."""
    if not llm.is_configured():
        raise staff.StaffError("AI 설정이 아직 없습니다. 키(또는 사내 AI 주소)를 넣고 저장하세요.")
    t = time.time()
    try:
        text = llm.generate("'연결 성공'이라고만 답하세요.", timeout=60)
    except llm.LLMError as e:
        raise staff.StaffError(f"연결 실패: {str(e).splitlines()[0][:300]}")
    return jsonify(ok=True, model=llm.last_model(), text=text.strip()[:100], seconds=round(time.time() - t, 1))


# ------------------------------------------------------------------ API: 📚 매뉴얼 배경지식 (AI에게 미리 알려 줄 내용)

@app.get("/api/manual-guide")
def manual_guide_get():
    from analyzer import manual_guide
    return jsonify(manual_guide.load())


@app.put("/api/manual-guide")
def manual_guide_put():
    from analyzer import manual_guide
    return jsonify(manual_guide.save(request.json or {}))


@app.post("/api/manual-guide/files")
def manual_guide_files():
    """참고 파일 올리기 (txt·md·csv·엑셀·워드·PDF, 최대 10개)."""
    from analyzer import manual_guide
    manual_guide.add_files(request.files.getlist("files"))
    return jsonify(manual_guide.load())


@app.delete("/api/manual-guide/files/<name>")
def manual_guide_file_del(name: str):
    from analyzer import manual_guide
    manual_guide.remove_file(name)
    return jsonify(manual_guide.load())


@app.get("/api/manual-guide/preview")
def manual_guide_preview():
    """AI에게 실제로 전달될 배경지식 글 (확인용)."""
    from analyzer import manual_guide
    rid = request.args.get("rid", "")
    return jsonify(text=manual_guide.prompt_block(rid if rid and _rec_ok(rid) else ""))


@app.get("/api/recordings/<rid>/brief")
def manual_brief_get(rid: str):
    from analyzer import manual_guide
    rec_dir_of(rid)
    return jsonify(text=manual_guide.brief(rid))


@app.put("/api/recordings/<rid>/brief")
def manual_brief_put(rid: str):
    """이번 매뉴얼에만 AI에게 줄 내용 (매뉴얼을 다시 만들 때도 쓰임)."""
    from analyzer import manual_guide
    rec_dir_of(rid)
    manual_guide.save_brief(rid, str((request.json or {}).get("text", "")))
    return jsonify(ok=True)


def _rec_ok(rid: str) -> bool:
    return bool(re.fullmatch(r"[^/\\]+", rid)) and ".." not in rid and (RECORDINGS_DIR / rid / "events.json").exists()


@app.post("/api/duty/plan")
def duty_plan():
    """말로 설명 → 업무 묶음 초안 (저장 안 함, 조립 편집기에 채움)."""
    desc = str((request.json or {}).get("description", "")).strip()
    if len(desc) < 5:
        raise staff.StaffError("어떤 업무 묶음인지 조금 더 자세히 설명해 주세요.")
    if not ai_ready():
        raise staff.StaffError("AI가 연결되어 있지 않아 초안을 만들 수 없습니다. 직접 조립하거나 .env에 AI 설정을 넣으세요.")
    from analyzer import duty_plan as dp
    try:
        return jsonify(dp.plan(desc))
    except llm.LLMError as e:
        raise staff.StaffError(f"AI가 답하지 못했습니다: {str(e).splitlines()[0][:200]}")


@app.post("/api/talk/save")
def talk_save():
    """말로 만든 개별 업무를 직원 고용 없이 저장 (업무 묶음의 빈 단계를 채울 때)."""
    from analyzer import talk
    from runner.agent import save_macro
    b = request.json or {}
    rd = Path(str(b.get("run_dir", ""))).resolve()
    if RUNS_DIR.resolve() not in rd.parents or not (rd / "agent_result.json").exists():
        raise staff.StaffError("첫 근무 기록을 찾지 못했습니다.")
    out = read_json(rd / "agent_result.json")
    if out.get("status") != "done" or not out.get("steps"):
        raise staff.StaffError("끝까지 성공하지 않은 업무는 저장할 수 없습니다.")
    plan = b.get("plan") or {}
    title = str(plan.get("title") or "새 업무").strip()[:30]
    m = read_json(save_macro(out, title))
    MANUALS_DIR.mkdir(exist_ok=True)
    (MANUALS_DIR / f"{m['id']}.md").write_text(talk.manual_md(title, plan, out), encoding="utf-8")
    return jsonify(id=m["id"], name=m["name"])


@app.post("/api/login/forget")
def login_forget():
    """저장한 로그인 정보(Windows 자격 증명 관리자) 지우기."""
    dom = str((request.json or {}).get("domain", "")).strip()
    return jsonify(ok=login.delete_cred(dom) if dom else False)


@app.get("/api/talk/recent")
def talk_recent():
    """최근 AI 직원 첫 근무 결과 5개 (창을 닫거나 새로고침해도 다시 볼 수 있게)."""
    out = []
    for d in sorted(RUNS_DIR.glob("agent_*"), key=lambda p: p.name, reverse=True)[:5]:
        try:
            r = read_json(d / "agent_result.json")
        except Exception:
            continue
        out.append({"run": d.name, "status": r.get("status"), "goal": str(r.get("goal", ""))[:80],
                    "time": datetime.fromtimestamp((d / "agent_result.json").stat().st_mtime).strftime("%m-%d %H:%M")})
    return jsonify(out)


@app.get("/api/talk/recent/<run>")
def talk_recent_one(run: str):
    """지난 첫 근무 결과 하나 (결과 화면을 다시 그릴 때)."""
    if not re.fullmatch(r"agent_[0-9_]+", run) or not (RUNS_DIR / run / "agent_result.json").exists():
        abort(404)
    return jsonify(read_json(RUNS_DIR / run / "agent_result.json"))


@app.get("/api/safety/view")
def safety_view_list():
    """'조회 화면 허용'을 켠 사이트 목록."""
    from runner import safety
    return jsonify(domains=safety.view_allowed())


@app.post("/api/safety/view")
def safety_view_set():
    """사이트의 '조회 화면 허용' 켜기·끄기 (팀장이 직접 누를 때만). 거래 단추·입력은 켜도 계속 막힌다."""
    from runner import safety
    b = request.json or {}
    try:
        return jsonify(domains=safety.set_view_allowed(str(b.get("domain", "")).strip(), bool(b.get("on"))))
    except ValueError as e:
        raise staff.StaffError(str(e))


@app.get("/api/staff/<sid>/manual")
def staff_manual(sid: str):
    """직원이 맡은 업무 묶음의 매뉴얼 (HTML): 묶음 단계 설명 + 개별 업무마다의 매뉴얼."""
    s = staff.load(sid)
    duty = staff.duty_of(s, request.args.get("duty") or (s["duties"][0]["id"] if s["duties"] else ""))
    kinds = {"run": "▶ 개별 업무", "calc": "🧮 계산·합치기", "ai": "🤖 AI에게 시키기", "approve": "📝 팀장 확인", "output": "📦 결과물"}
    md = [f"# {duty['name']}", "", "## 업무 묶음 순서", ""]
    for i, st in enumerate(duty["steps"], 1):
        extra = {"ai": st.get("instruction", ""), "approve": st.get("message", ""),
                 "output": {"excel": "엑셀", "pdf": "PDF 보고서", "both": "엑셀 + PDF 보고서"}.get(st.get("kind"), "")}.get(st["type"], "")
        md.append(f"{i}. **{kinds[st['type']]}** · {st['name']}" + (f" — {extra}" if extra else ""))
    for st in duty["steps"]:
        p = MANUALS_DIR / f"{st.get('macro', '')}.md" if st["type"] == "run" else None
        if p and p.exists():
            body = re.sub(r"^# ", "### ", fix_josa(p.read_text(encoding="utf-8")), flags=re.M)
            body = re.sub(r"^## ", "#### ", body, flags=re.M)
            md += ["", f"## 개별 업무: {st['name']}", "", body]
        elif p:
            md += ["", f"## 개별 업무: {st['name']}", "", "_매뉴얼이 아직 없습니다 (녹화 업무는 ③ 매뉴얼 탭에서 만듭니다)._"]
    return jsonify(html=md_to_html("\n".join(md)))


@app.post("/api/staff/<sid>/ack")
def staff_ack(sid: str):
    """보고 확인 → 대기."""
    return jsonify(_staff_view(staff.acknowledge(sid)))


# ------------------------------------------------------------------ API: 업무 연결 (A 결과 → B 입력)

CHAINS_DIR = ROOT / "chains"


def chain_path_of(cid: str) -> Path:
    p = CHAINS_DIR / f"{cid}.json"
    if "/" in cid or "\\" in cid or ".." in cid or not p.exists():
        abort(404, "업무 연결을 찾을 수 없습니다")
    return p


def chain_view(c: dict) -> dict:
    """연결 목록용: 각 단계 매크로 이름·종류와 설정 문제."""
    from runner.chain import validate
    steps = []
    for s in c.get("steps", []):
        mp = MACROS_DIR / f"{s.get('macro', '')}.json"
        m = read_json(mp) if mp.exists() else {}
        steps.append({**s, "name": m.get("name") or s.get("macro"), "kind": m.get("kind", "web"), "exists": mp.exists()})
    return {**c, "steps": steps, "problems": validate(c)}


@app.get("/api/chains")
def chains():
    """저장된 업무 연결 목록."""
    if not CHAINS_DIR.exists():
        return jsonify([])
    items = [chain_view(read_json(p)) for p in sorted(CHAINS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)]
    return jsonify(items)


@app.post("/api/chains")
def chain_save():
    """업무 연결 저장. body: {name, steps: [{macro, link_var}]}"""
    from runner.chain import validate
    body = request.json or {}
    name = str(body.get("name", "")).strip()[:40]
    steps = [{"macro": str(s.get("macro", "")), **({"link_var": str(s["link_var"])} if i and s.get("link_var") else {})}
             for i, s in enumerate(body.get("steps") or [])]
    if not name:
        return jsonify(error="연결 이름을 입력하세요."), 400
    chain = {"id": re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_") + time.strftime("_%Y%m%d_%H%M%S"),
             "name": name, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": steps}
    problems = validate(chain)
    if problems:
        return jsonify(error=" / ".join(problems)), 400
    CHAINS_DIR.mkdir(exist_ok=True)
    (CHAINS_DIR / f"{chain['id']}.json").write_text(json.dumps(chain, ensure_ascii=False, indent=2), encoding="utf-8")
    return jsonify(chain_view(chain))


@app.post("/api/chains/<cid>/delete")
def chain_delete(cid: str):
    """업무 연결 삭제 (매크로는 지우지 않음)."""
    chain_path_of(cid).unlink()
    return jsonify(ok=True)


# ------------------------------------------------------------------ API: 작업

@app.post("/api/jobs")
def create_job():
    """작업 시작. kind: record / interpret / macro / questions / manual / run / chain / edit"""
    body = request.json or {}
    kind = body.get("kind")
    no_ai = [] if body.get("use_ai") else ["--no-ai"]
    extra_meta: dict = {}

    if kind == "record":
        name = str(body.get("name", "")).strip()
        if not name:
            return jsonify(error="녹화 이름을 입력하세요."), 400
        if body.get("source") == "window":
            from recorder.window_record import list_windows
            try:
                hwnd = int(body.get("hwnd"))
            except (TypeError, ValueError):
                return jsonify(error="녹화할 창을 고르세요."), 400
            if hwnd not in {w["hwnd"] for w in list_windows()}:
                return jsonify(error="고른 창이 닫혔거나 녹화할 수 없는 창입니다. 창 목록을 새로 고친 뒤 다시 고르세요."), 400
            RUNS_DIR.mkdir(exist_ok=True)
            ctl = RUNS_DIR / f"_winrec_{time.time_ns()}.json"
            ctl.write_text(json.dumps({"pause": False, "stop": False}), encoding="utf-8")
            extra_meta["control"] = str(ctl)
            cmd = [PY, "-m", "recorder.window_record", "--hwnd", str(hwnd), "--name", name, "--control", str(ctl)]
            if body.get("keep_values"):
                cmd.append("--keep-values")
            if body.get("mask") is False:   # 🔒 사진 속 개인정보 자동 가리기 (기본 켬)
                cmd.append("--no-mask")
        elif body.get("source") == "excel":
            if not excel_installed():
                return jsonify(error="이 PC에 Microsoft Excel이 없어 엑셀 녹화를 할 수 없습니다."), 400
            path = excel_file_of(str(body.get("file", "")))
            cmd = [PY, "-m", "recorder.excel_record", "--file", str(path), "--name", name]
        else:
            url = str(body.get("url", "")).strip() or MOCK_URL
            if url.startswith(MOCK_URL) and not mock_alive():
                start_mock()
            cmd = [PY, "-m", "recorder.record", "--url", url, "--name", name]
            if body.get("mask") is False:
                cmd.append("--no-mask")
    elif kind in ("interpret", "macro", "questions", "manual"):
        rid = str(body.get("rid", ""))
        rec_dir_of(rid)
        module = {"interpret": "analyzer.interpret", "macro": "analyzer.variables",
                  "questions": "analyzer.questions", "manual": "analyzer.manual"}[kind]
        cmd = [PY, "-m", module, rid, *no_ai]
    elif kind == "run":
        path = macro_path_of(str(body.get("mid", "")))
        need = _macro_resources(read_json(path))
        if _resource_clash(need):
            return jsonify(error=f"지금은 실행할 수 없습니다: {_resource_clash(need)}. 끝난 뒤 다시 실행하세요."), 409
        extra_meta["resources"] = sorted(need)
        cmd = [PY, "-m", "runner.macro", str(path), "--yes"]
        for k, v in (body.get("values") or {}).items():
            cmd += ["--var", f"{k}={v}"]
        if body.get("allow_changes"):
            cmd.append("--allow-changes")
        if not body.get("checks", True):
            cmd.append("--no-checks")
        if body.get("headless"):
            cmd.append("--headless")
        if read_json(path).get("kind") == "excel":
            if not excel_installed():
                return jsonify(error="이 PC에 Microsoft Excel이 없어 엑셀 매크로를 실행할 수 없습니다."), 400
            if body.get("resume_from"):   # 멈췄던 단계부터 '_중단' 파일로 이어서
                rf = (ROOT / str(body.get("resume_file", ""))).resolve()
                if RUNS_DIR.resolve() not in rf.parents or not rf.is_file() or not rf.stem.endswith("_중단"):
                    return jsonify(error="이어서 할 중단 파일을 찾을 수 없습니다."), 400
                cmd += ["--resume-from", str(int(body["resume_from"])), "--resume-file", str(rf)]
        else:   # 웹·창 매크로: 실패하면 창을 열어 둔 채 결정(다시 시도·건너뛰기·끝내기)을 기다림
            RUNS_DIR.mkdir(exist_ok=True)
            ctl = RUNS_DIR / f"_runctl_{time.time_ns()}.json"
            ctl.write_text(json.dumps({"decision": ""}), encoding="utf-8")
            extra_meta["run_control"] = str(ctl)
            cmd += ["--control", str(ctl)]
            if uses_mock(path):
                start_mock()
    elif kind == "edit":
        rid = str(body.get("rid", ""))
        rec_dir_of(rid)
        req = str(body.get("request", "")).strip()
        if not req:
            return jsonify(error="무엇을 바꿀지 입력하세요."), 400
        if not ai_ready():
            return jsonify(error="말로 고치기는 AI가 필요합니다. .env에 AI 키(또는 사내 AI 주소)를 넣으세요."), 400
        mp = MACROS_DIR / f"{rid}.json"
        need = _macro_resources(read_json(mp)) if mp.exists() else set()
        if _resource_clash(need):   # 변경안을 만들며 시험 실행을 하므로
            return jsonify(error=f"지금은 시험 실행을 할 수 없습니다: {_resource_clash(need)}. 끝난 뒤 다시 하세요."), 409
        extra_meta["resources"] = sorted(need)
        RUNS_DIR.mkdir(exist_ok=True)
        stamp = int(time.time() * 1000)
        rfile, vfile = RUNS_DIR / f"_edit_req_{stamp}.json", RUNS_DIR / f"_edit_values_{stamp}.json"
        rfile.write_text(json.dumps({"request": req[:2000]}, ensure_ascii=False), encoding="utf-8")
        vfile.write_text(json.dumps(body.get("values") or {}, ensure_ascii=False), encoding="utf-8")
        cmd = [PY, "-m", "analyzer.edit", rid, "--request-file", str(rfile), "--values", str(vfile)]
        if uses_mock(MACROS_DIR / f"{rid}.json"):
            start_mock()
    elif kind == "agent":   # 말로 고용: AI 직원의 첫 근무(교육). 지시문은 임시 파일로 넘기고 실행기가 읽은 뒤 지움
        goal, url = str(body.get("goal", "")).strip(), str(body.get("url", "")).strip()
        if not goal or not re.match(r"^https?://\S+$", url):
            return jsonify(error="업무 지시문과 http(s):// 로 시작하는 시작 주소가 필요합니다."), 400
        if not ai_ready():
            return jsonify(error="말로 고용하기는 AI가 필요합니다. .env에 AI 키(또는 사내 AI 주소)를 넣으세요."), 400
        RUNS_DIR.mkdir(exist_ok=True)
        gfile = RUNS_DIR / f"_agent_goal_{int(time.time() * 1000)}.txt"
        gfile.write_text(goal[:4000], encoding="utf-8")
        steps = max(5, min(40, int(body.get("max_steps") or 40)))
        cmd = [PY, "-m", "runner.agent", "--goal-file", str(gfile), "--url", url, "--max-steps", str(steps)]
        prev = [str(x) for x in (body.get("prev_runs") or []) if re.fullmatch(r"agent_[0-9_]+", str(x))][-5:]
        if prev:   # 같은 업무를 다시 시도: 앞선 시도를 대안 분석에 넘긴다
            cmd += ["--prev", ",".join(prev)]
        lg = body.get("login") or {}
        if lg.get("user") and lg.get("password"):   # AI 직원이 요청한 로그인 정보
            if lg.get("save") and lg.get("domain"):
                login.save_cred(str(lg["domain"]), str(lg["user"]), str(lg["password"]))
            else:   # 저장하지 않음: 이번 근무에만 쓰는 임시 파일 (실행기가 읽고 바로 지움)
                lfile = RUNS_DIR / f"_agent_login_{int(time.time() * 1000)}.json"
                lfile.write_text(json.dumps({"user": lg["user"], "password": lg["password"]}), encoding="utf-8")
                cmd += ["--login-file", str(lfile)]
    elif kind == "login":   # 로그인 기억: 보이는 브라우저 창을 열어 사람이 직접 로그인
        url = str(body.get("url", "")).strip()
        if not re.match(r"^https?://\S+$", url):
            return jsonify(error="http(s):// 로 시작하는 주소가 필요합니다."), 400
        cmd = [PY, "-m", "runner.login", "--url", url]
        if is_mock_url(url):
            start_mock()
    elif kind == "chain":
        path = chain_path_of(str(body.get("cid", "")))
        chain = read_json(path)
        need = set()
        for s in chain["steps"]:
            if (MACROS_DIR / f"{s['macro']}.json").exists():
                need |= _macro_resources(read_json(MACROS_DIR / f"{s['macro']}.json"))
        if _resource_clash(need):
            return jsonify(error=f"지금은 실행할 수 없습니다: {_resource_clash(need)}. 끝난 뒤 다시 실행하세요."), 409
        extra_meta["resources"] = sorted(need)
        # 단계별 변수 값은 명령줄 대신 임시 파일로 넘긴다 (비밀번호가 프로세스 목록에 보이지 않게, 실행기가 읽고 지움)
        RUNS_DIR.mkdir(exist_ok=True)
        vfile = RUNS_DIR / f"_chain_values_{int(time.time() * 1000)}.json"
        vfile.write_text(json.dumps(body.get("values") or {}, ensure_ascii=False), encoding="utf-8")
        cmd = [PY, "-m", "runner.chain", str(path), "--values", str(vfile)]
        if body.get("allow_changes"):
            cmd.append("--allow-changes")
        if not body.get("checks", True):
            cmd.append("--no-checks")
        if body.get("headless"):
            cmd.append("--headless")
        kinds = {read_json(MACROS_DIR / f"{s['macro']}.json").get("kind", "web")
                 for s in chain["steps"] if (MACROS_DIR / f"{s['macro']}.json").exists()}
        if "excel" in kinds and not excel_installed():
            vfile.unlink(missing_ok=True)
            return jsonify(error="연결에 엑셀 매크로가 있는데 이 PC에 Microsoft Excel이 없습니다."), 400
        if any(uses_mock(MACROS_DIR / f"{s['macro']}.json") for s in chain["steps"]):
            start_mock()
    else:
        return jsonify(error=f"알 수 없는 작업: {kind}"), 400

    job = start_job(kind, cmd, {**{k: v for k, v in body.items() if k != "values"}, **extra_meta})
    return jsonify(id=job["id"])


@app.get("/api/windows")
def windows_list():
    """창 녹화용: 지금 열려 있는 프로그램 창 목록."""
    from recorder.window_record import list_windows
    return jsonify(list_windows())


@app.post("/api/jobs/<jid>/control")
def job_control(jid: str):
    """창 녹화 일시정지·다시 시작·끝내기. action: pause | resume | stop"""
    job = _jobs.get(jid)
    ctl = (job or {}).get("meta", {}).get("control")
    if not job or not ctl or job["status"] != "running":
        return jsonify(error="진행 중인 창 녹화가 없습니다."), 400
    action = (request.json or {}).get("action")
    if action not in ("pause", "resume", "stop"):
        return jsonify(error="알 수 없는 동작입니다."), 400
    p = Path(ctl)
    try:
        cur = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        cur = {"pause": False, "stop": False}
    cur["pause"] = action == "pause" if action != "stop" else cur.get("pause", False)
    cur["stop"] = action == "stop"
    p.write_text(json.dumps(cur), encoding="utf-8")
    return jsonify(ok=True, paused=cur["pause"])


@app.get("/api/jobs/<jid>")
def job_status(jid: str):
    """작업 진행 상태와 로그."""
    job = _jobs.get(jid)
    if not job:
        abort(404)
    return jsonify({**{k: job[k] for k in ("id", "kind", "status", "log", "result", "returncode")}, "paused": job.get("paused")})


@app.get("/api/jobs-running")
def jobs_running():
    """진행 중인 매크로 실행 (화면을 새로 고쳐도 '멈춤 — 결정 대기'를 다시 이어 받으려고)."""
    return jsonify([{"id": j["id"], "mid": j.get("meta", {}).get("mid", ""), "paused": j.get("paused")}
                    for j in _jobs.values() if j["kind"] == "run" and j["status"] == "running"])


@app.post("/api/jobs/<jid>/decide")
def job_decide(jid: str):
    """매크로가 실패한 단계에서 멈춰 있을 때: retry(같은 단계 다시) · skip(건너뛰고 계속) · stop(끝내기)."""
    job = _jobs.get(jid)
    ctl = (job or {}).get("meta", {}).get("run_control")
    if not job or not ctl or job["status"] != "running" or not job.get("paused"):
        return jsonify(error="결정을 기다리는 매크로 실행이 없습니다."), 400
    action = (request.json or {}).get("action")
    if action not in ("retry", "skip", "stop"):
        return jsonify(error="알 수 없는 결정입니다."), 400
    Path(ctl).write_text(json.dumps({"decision": action}), encoding="utf-8")
    job["paused"] = None
    return jsonify(ok=True)


@app.errorhandler(400)
def bad_request(e):
    """API 400은 JSON으로 (화면에 이유를 보여 주기 위해)."""
    if request.path.startswith("/api/"):
        return jsonify(error=getattr(e, "description", "잘못된 요청")), 400
    return e


@app.errorhandler(404)
def not_found(e):
    """API 404는 JSON으로."""
    if request.path.startswith("/api/"):
        return jsonify(error=getattr(e, "description", "없음")), 404
    return e


def main() -> None:
    """가상 업무 시스템을 켜고, 관리 화면 서버를 띄운 뒤 브라우저를 연다."""
    import socket
    url = f"http://localhost:{PORT}"
    with socket.socket() as s:   # 이미 켜져 있으면 브라우저만 열고 끝낸다
        if s.connect_ex(("127.0.0.1", PORT)) == 0:
            print(f"관리 화면이 이미 실행 중입니다: {url}")
            webbrowser.open(url)
            return
    # 시험용 가상 시스템은 처음부터 켜지 않는다. 가상 사이트를 녹화·실행·열 때만 자동으로 켠다.
    print(f"관리 화면: {url}  (끄려면 이 창을 닫거나 Ctrl+C)")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    threading.Thread(target=_scheduler_thread, daemon=True).start()   # ⏰ 예약 근무 · 🚦 줄 세우기
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)


def _scheduler_thread() -> None:
    with app.app_context():   # 예약 근무는 화면 요청 없이 돌기 때문에 앱 문맥 안에서
        _scheduler_loop()


if __name__ == "__main__":
    main()
