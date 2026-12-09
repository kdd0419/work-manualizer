"""부서 매뉴얼 포털 서버 (Flask). 개인 업무 도우미(app/)와 따로 실행한다.

실행: python -m portal.server   (또는 포털시작.bat / docker compose up)
주소: http://localhost:8100   (.env의 PORTAL_HOST·PORTAL_PORT로 바꿈. 팀원 PC에서 접속하려면 PORTAL_HOST=0.0.0.0)

권한 (역할):
  admin   전체 관리자 — 부서 만들기·사용자 전체 관리·부서 관리자 지정
  manager 부서 관리자 — 자기 부서 사람 추가·사용 중지·비밀번호 초기화 (+ 부서원이 할 수 있는 일 모두)
  member  부서원      — 자기 부서 매뉴얼 보기·올리기·고치기 (같은 부서면 누구나, 승인 절차 없음 — 다음 단계)
처음 실행하면 계정이 없으므로 첫 화면에서 전체 관리자 계정을 만든다.

보안 (POC 기준): 비밀번호는 해시로만 저장, 로그인 쿠키는 서명·HttpOnly, 바꾸는 요청은 전용 머리글이 있어야 받음(다른 사이트에서 위조 요청 차단),
로그인 5번 실패하면 5분 잠금. 실제 운영 전에는 https와 회사 보안 검토가 필요하다.
"""
import argparse
import os
import re
import secrets
import time
from datetime import timedelta
from functools import wraps
from pathlib import Path

import io

from flask import Flask, g, jsonify, request, send_file, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

from . import db
from . import manuals as mstore

try:   # 개인 도우미와 같은 .env를 쓸 수 있게 (없어도 됨, Docker에서는 환경 변수로)
    from dotenv import load_dotenv
    load_dotenv(db.ROOT / ".env")
except Exception:
    pass

APP_NAME = "dept-manual-portal"
ROLES = {"admin": "전체 관리자", "manager": "부서 관리자", "member": "부서원"}
MIN_PW = 8
LOCK_FAILS, LOCK_SEC = 5, 300

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.json.ensure_ascii = False
app.secret_key = db.secret_key()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_NAME="portal_session",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=8), MAX_CONTENT_LENGTH=200 * 1024 * 1024)
db.init()
_fails: dict[str, tuple[int, float]] = {}   # 아이디 → (실패 수, 잠금 끝나는 시각)


class PortalError(Exception):
    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


@app.errorhandler(PortalError)
def _portal_error(e: PortalError):
    return jsonify(error=str(e)), e.code


# ------------------------------------------------------------------ 요청 공통

def con():
    if "con" not in g:
        g.con = db.connect()
    return g.con


@app.teardown_appcontext
def _close(_):
    c = g.pop("con", None)
    if c is not None:
        c.close()


@app.before_request
def _guard():
    # 바꾸는 요청은 포털 화면이 붙이는 머리글이 있어야 받는다 (다른 사이트의 위조 요청 차단)
    if request.method in ("POST", "PUT", "DELETE") and request.path.startswith("/api/") \
            and request.headers.get("X-Portal-Request") != "1":
        return jsonify(error="잘못된 요청입니다."), 400


@app.after_request
def _headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"   # PDF 미리보기를 포털 안에서만 띄움
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; font-src 'self' data: https://cdn.jsdelivr.net; "
        "frame-src 'self'; frame-ancestors 'self'; object-src 'none'; base-uri 'none'; form-action 'self'")
    return resp


def body() -> dict:
    return request.get_json(silent=True) or {}


def user_dict(r) -> dict:
    d = dict(r)
    d.pop("password_hash", None)
    d["role_name"] = ROLES[d["role"]]
    d["active"] = bool(d["active"])
    d["must_change_pw"] = bool(d["must_change_pw"])
    if d.get("dept_id"):
        row = con().execute("SELECT name FROM departments WHERE id=?", (d["dept_id"],)).fetchone()
        d["dept_name"] = row["name"] if row else ""
    else:
        d["dept_name"] = ""
    return d


def me() -> dict | None:
    uid = session.get("uid")
    if not uid:
        return None
    r = con().execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    if not r or session.get("ver") != r["password_hash"][-12:]:   # 비밀번호가 바뀌면 다른 곳의 로그인은 끊김
        session.clear()
        return None
    return user_dict(r)


def need(*roles):
    """로그인(과 역할) 확인. 비밀번호를 바꿔야 하는 사람은 비밀번호 변경만 허용."""
    def deco(fn):
        @wraps(fn)
        def wrap(*a, **kw):
            u = me()
            if not u:
                raise PortalError("로그인이 필요합니다.", 401)
            if u["must_change_pw"] and fn.__name__ not in ("change_password", "whoami", "logout"):
                raise PortalError("먼저 비밀번호를 바꿔 주세요.", 403)
            if roles and u["role"] not in roles:
                raise PortalError("이 기능을 쓸 권한이 없습니다.", 403)
            g.user = u
            return fn(*a, **kw)
        return wrap
    return deco


def check_pw(pw: str) -> str:
    if len(pw) < MIN_PW:
        raise PortalError(f"비밀번호는 {MIN_PW}자 이상으로 정하세요.")
    if pw.isdigit() or pw.isalpha():
        raise PortalError("비밀번호는 글자와 숫자를 섞어 정하세요.")
    return pw


def check_username(u: str) -> str:
    u = (u or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,30}", u):
        raise PortalError("아이디는 영문·숫자·. _ - 로 3~30자로 정하세요.")
    return u


def check_name(n: str) -> str:
    n = " ".join(str(n or "").split())
    if not n or len(n) > 30:
        raise PortalError("이름을 30자 이내로 입력하세요.")
    return n


def dept_exists(dept_id) -> int:
    try:
        dept_id = int(dept_id)
    except (TypeError, ValueError):
        raise PortalError("부서를 고르세요.")
    if not con().execute("SELECT 1 FROM departments WHERE id=?", (dept_id,)).fetchone():
        raise PortalError("없는 부서입니다.")
    return dept_id


def temp_password() -> str:
    """임시 비밀번호 (헷갈리는 글자 빼고 10자, 글자+숫자)."""
    abc = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ"
    num = "23456789"
    pw = [secrets.choice(abc) for _ in range(7)] + [secrets.choice(num) for _ in range(3)]
    secrets.SystemRandom().shuffle(pw)
    return "".join(pw)


def active_admins() -> int:
    return con().execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0]


# ------------------------------------------------------------------ 화면·상태

@app.get("/")
def index():
    return send_from_directory(app.static_folder, "portal.html")


@app.get("/api/ping")
def ping():
    """개인 업무 도우미가 '포털이 켜져 있는지' 확인할 때 쓴다."""
    return jsonify(ok=True, app=APP_NAME)


@app.get("/api/setup")
def setup_needed():
    return jsonify(needed=con().execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0)


@app.post("/api/setup")
def setup():
    """처음 한 번: 전체 관리자 계정 만들기 (계정이 하나라도 있으면 거절)."""
    c = con()
    if c.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        raise PortalError("이미 관리자 계정이 있습니다. 로그인하세요.", 409)
    b = body()
    username, name, pw = check_username(b.get("username")), check_name(b.get("name")), check_pw(str(b.get("password", "")))
    c.execute("INSERT INTO users (username, name, password_hash, role, created_at) VALUES (?,?,?,?,?)",
              (username, name, generate_password_hash(pw), "admin", db.now()))
    u = dict(c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone())
    db.log(c, u, "관리자 계정 만듦", username)
    c.commit()
    return jsonify(ok=True)


# ------------------------------------------------------------------ 로그인

@app.post("/api/login")
def login():
    b = body()
    username = str(b.get("username", "")).strip().lower()
    fails, until = _fails.get(username, (0, 0))
    if until > time.time():
        raise PortalError(f"로그인을 여러 번 실패해 잠겼습니다. {int((until - time.time()) // 60) + 1}분 뒤 다시 시도하세요.", 429)
    c = con()
    r = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not r or not check_password_hash(r["password_hash"], str(b.get("password", ""))):
        fails += 1
        _fails[username] = (fails, time.time() + LOCK_SEC if fails >= LOCK_FAILS else 0)
        db.log(c, None, "로그인 실패", username)
        c.commit()
        raise PortalError("아이디 또는 비밀번호가 맞지 않습니다." + (" (5번 틀려 5분 동안 잠깁니다)" if fails >= LOCK_FAILS else ""), 401)
    if not r["active"]:
        raise PortalError("사용이 중지된 계정입니다. 부서 관리자에게 문의하세요.", 403)
    _fails.pop(username, None)
    session.clear()
    session.permanent = True
    session["uid"], session["ver"] = r["id"], r["password_hash"][-12:]
    c.execute("UPDATE users SET last_login=? WHERE id=?", (db.now(), r["id"]))
    db.log(c, dict(r), "로그인")
    c.commit()
    return jsonify(user_dict(r))


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/me")
def whoami():
    u = me()
    if not u:
        raise PortalError("로그인이 필요합니다.", 401)
    return jsonify(u)


@app.post("/api/me/password")
@need()
def change_password():
    b = body()
    c = con()
    r = c.execute("SELECT * FROM users WHERE id=?", (g.user["id"],)).fetchone()
    if not check_password_hash(r["password_hash"], str(b.get("old", ""))):
        raise PortalError("지금 비밀번호가 맞지 않습니다.")
    new = check_pw(str(b.get("new", "")))
    if new == b.get("old"):
        raise PortalError("지금과 다른 비밀번호로 정하세요.")
    h = generate_password_hash(new)
    c.execute("UPDATE users SET password_hash=?, must_change_pw=0 WHERE id=?", (h, r["id"]))
    db.log(c, g.user, "비밀번호 변경")
    c.commit()
    session["ver"] = h[-12:]
    return jsonify(ok=True)


# ------------------------------------------------------------------ 부서 (전체 관리자)

@app.get("/api/departments")
@need()
def departments():
    c = con()
    rows = c.execute("""SELECT d.*, (SELECT COUNT(*) FROM users u WHERE u.dept_id=d.id AND u.active=1) AS users,
                        (SELECT COUNT(*) FROM manuals m WHERE m.dept_id=d.id AND m.deleted=0) AS manuals,
                        (SELECT GROUP_CONCAT(u.name, ', ') FROM users u WHERE u.dept_id=d.id AND u.role='manager' AND u.active=1) AS managers
                        FROM departments d ORDER BY d.name""").fetchall()
    out = [dict(r) for r in rows]
    if g.user["role"] != "admin":   # 다른 부서 정보는 보이지 않게
        out = [d for d in out if d["id"] == g.user["dept_id"]]
    return jsonify(out)


@app.post("/api/departments")
@need("admin")
def dept_add():
    name = check_name(body().get("name"))
    c = con()
    if c.execute("SELECT 1 FROM departments WHERE name=?", (name,)).fetchone():
        raise PortalError(f"'{name}' 부서가 이미 있습니다.")
    c.execute("INSERT INTO departments (name, created_at) VALUES (?,?)", (name, db.now()))
    db.log(c, g.user, "부서 만듦", name)
    c.commit()
    return jsonify(ok=True)


@app.put("/api/departments/<int:did>")
@need("admin")
def dept_rename(did: int):
    dept_exists(did)
    name = check_name(body().get("name"))
    c = con()
    if c.execute("SELECT 1 FROM departments WHERE name=? AND id<>?", (name, did)).fetchone():
        raise PortalError(f"'{name}' 부서가 이미 있습니다.")
    old = c.execute("SELECT name FROM departments WHERE id=?", (did,)).fetchone()["name"]
    c.execute("UPDATE departments SET name=? WHERE id=?", (name, did))
    db.log(c, g.user, "부서 이름 변경", f"{old} → {name}", dept_id=did)
    c.commit()
    return jsonify(ok=True)


@app.delete("/api/departments/<int:did>")
@need("admin")
def dept_delete(did: int):
    dept_exists(did)
    c = con()
    if c.execute("SELECT COUNT(*) FROM users WHERE dept_id=?", (did,)).fetchone()[0]:
        raise PortalError("이 부서에 속한 사용자가 있어 지울 수 없습니다. 먼저 사용자를 다른 부서로 옮기세요.")
    if c.execute("SELECT COUNT(*) FROM manuals WHERE dept_id=?", (did,)).fetchone()[0]:
        raise PortalError("이 부서에 매뉴얼(지운 것 포함)이 있어 지울 수 없습니다.")
    name = c.execute("SELECT name FROM departments WHERE id=?", (did,)).fetchone()["name"]
    c.execute("DELETE FROM departments WHERE id=?", (did,))
    db.log(c, g.user, "부서 지움", name, dept_id=did)
    c.commit()
    return jsonify(ok=True)


# ------------------------------------------------------------------ 사용자 (전체 관리자: 모두 / 부서 관리자: 자기 부서)

def _scope_user(uid: int) -> dict:
    r = con().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not r:
        raise PortalError("없는 사용자입니다.", 404)
    u = dict(r)
    if g.user["role"] == "manager" and (u["dept_id"] != g.user["dept_id"] or u["role"] == "admin"):
        raise PortalError("다른 부서 사용자는 관리할 수 없습니다.", 403)
    return u


@app.get("/api/users")
@need("admin", "manager")
def users():
    c = con()
    if g.user["role"] == "admin":
        rows = c.execute("SELECT * FROM users ORDER BY active DESC, dept_id, role, name").fetchall()
    else:
        rows = c.execute("SELECT * FROM users WHERE dept_id=? ORDER BY active DESC, role, name", (g.user["dept_id"],)).fetchall()
    return jsonify([user_dict(r) for r in rows])


@app.post("/api/users")
@need("admin", "manager")
def user_add():
    b = body()
    c = con()
    username, name = check_username(b.get("username")), check_name(b.get("name"))
    if g.user["role"] == "manager":   # 부서 관리자는 자기 부서 '부서원'만 추가
        role, dept = "member", g.user["dept_id"]
    else:
        role = b.get("role") if b.get("role") in ROLES else "member"
        dept = None if role == "admin" else dept_exists(b.get("dept_id"))
    if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        raise PortalError(f"'{username}' 아이디가 이미 있습니다.")
    pw = temp_password()
    c.execute("INSERT INTO users (username, name, password_hash, role, dept_id, must_change_pw, created_at) VALUES (?,?,?,?,?,1,?)",
              (username, name, generate_password_hash(pw), role, dept, db.now()))
    db.log(c, g.user, "사용자 추가", f"{name}({username}) · {ROLES[role]}", dept_id=dept)
    c.commit()
    return jsonify(ok=True, username=username, temp_password=pw)


@app.put("/api/users/<int:uid>")
@need("admin", "manager")
def user_edit(uid: int):
    u = _scope_user(uid)
    b = body()
    c = con()
    name = check_name(b.get("name", u["name"]))
    active = bool(b.get("active", u["active"]))
    role, dept = u["role"], u["dept_id"]
    if g.user["role"] == "admin":
        role = b.get("role", role) if b.get("role", role) in ROLES else role
        dept = None if role == "admin" else dept_exists(b.get("dept_id", dept))
    if u["id"] == g.user["id"] and (not active or role != u["role"]):
        raise PortalError("자기 계정의 역할을 바꾸거나 사용 중지할 수 없습니다.")
    if u["role"] == "admin" and u["active"] and (role != "admin" or not active) and active_admins() <= 1:
        raise PortalError("전체 관리자가 한 명은 있어야 합니다.")
    c.execute("UPDATE users SET name=?, role=?, dept_id=?, active=? WHERE id=?", (name, role, dept, int(active), uid))
    changes = [x for x in (
        f"이름 {u['name']}→{name}" if name != u["name"] else "",
        f"역할 {ROLES[u['role']]}→{ROLES[role]}" if role != u["role"] else "",
        "부서 이동" if dept != u["dept_id"] else "",
        ("사용 재개" if active else "사용 중지") if active != bool(u["active"]) else "") if x]
    db.log(c, g.user, "사용자 변경", f"{u['name']}({u['username']})", ", ".join(changes), dept_id=dept)
    c.commit()
    return jsonify(ok=True)


@app.post("/api/users/<int:uid>/reset-password")
@need("admin", "manager")
def user_reset_pw(uid: int):
    u = _scope_user(uid)
    pw = temp_password()
    c = con()
    c.execute("UPDATE users SET password_hash=?, must_change_pw=1 WHERE id=?", (generate_password_hash(pw), uid))
    db.log(c, g.user, "비밀번호 초기화", f"{u['name']}({u['username']})", dept_id=u["dept_id"])
    c.commit()
    return jsonify(ok=True, temp_password=pw)


# ------------------------------------------------------------------ 기록

def _audit_rows(limit: int | None = 300) -> list[dict]:
    """기록 검색: q(글자) · action(종류) · frm/to(날짜) · dept(전체 관리자만). 부서 관리자는 자기 부서 기록만."""
    a = request.args
    sql, args = "SELECT a.*, d.name AS dept_name FROM audit a LEFT JOIN departments d ON d.id=a.dept_id WHERE 1=1", []
    if g.user["role"] != "admin":
        sql += " AND a.dept_id=?"
        args.append(g.user["dept_id"])
    elif a.get("dept"):
        sql += " AND a.dept_id=?"
        args.append(int(a["dept"]))
    if a.get("action"):
        sql += " AND a.action=?"
        args.append(a["action"])
    if a.get("q"):
        q = f"%{a['q'].strip()}%"
        sql += " AND (a.username LIKE ? OR a.target LIKE ? OR a.detail LIKE ? OR a.action LIKE ?)"
        args += [q, q, q, q]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.get("frm", "")):
        sql += " AND a.at >= ?"
        args.append(a["frm"])
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.get("to", "")):
        sql += " AND a.at < date(?, '+1 day')"
        args.append(a["to"])
    sql += " ORDER BY a.id DESC" + (f" LIMIT {int(limit)}" if limit else " LIMIT 50000")
    return [dict(r) for r in con().execute(sql, args).fetchall()]


@app.get("/api/audit")
@need("admin", "manager")
def audit():
    c = con()
    scope = "" if g.user["role"] == "admin" else " WHERE dept_id=?"
    actions = [r[0] for r in c.execute(f"SELECT DISTINCT action FROM audit{scope} ORDER BY action",
                                        () if not scope else (g.user["dept_id"],)).fetchall()]
    return jsonify(rows=_audit_rows(), actions=actions)


@app.get("/api/audit.csv")
@need("admin", "manager")
def audit_csv():
    """기록을 엑셀에서 열 수 있는 CSV로 (지금 검색 조건 그대로, 한글이 깨지지 않게 BOM 포함)."""
    import csv
    rows = _audit_rows(limit=None)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["때", "누가", "부서", "무엇을", "대상", "내용"])
    for r in rows:
        w.writerow([r["at"], r["username"] or "", r["dept_name"] or "", r["action"], r["target"] or "", r["detail"] or ""])
    db.log(con(), g.user, "기록 내려받음", f"{len(rows)}건")
    con().commit()
    data = ("﻿" + buf.getvalue()).encode("utf-8")
    return send_file(io.BytesIO(data), mimetype="text/csv", as_attachment=True,
                     download_name=f"포털기록_{time.strftime('%Y%m%d_%H%M')}.csv")


@app.get("/api/admin/backup")
@need("admin")
def admin_backup():
    """포털 데이터 백업 (전체 관리자만): DB 사본 + 올린 매뉴얼 전부. 로그인 비밀 키는 넣지 않는다."""
    import sqlite3
    import tempfile
    import zipfile
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "portal.db"
        dst = sqlite3.connect(snap)
        con().backup(dst)   # 쓰는 중이어도 일관된 사본
        dst.close()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, "portal.db")
            if mstore.STORE.exists():
                for p in mstore.STORE.rglob("*"):
                    if p.is_file():
                        z.write(p, "manuals/" + p.relative_to(mstore.STORE).as_posix())
            z.writestr("백업_안내.txt", "부서 매뉴얼 포털 백업\n되살리기: 포털을 끄고 데이터 폴더(portal_data)에 portal.db와 manuals 폴더를 그대로 넣은 뒤 다시 켭니다.\n"
                                        "로그인 비밀 키는 들어 있지 않아, 되살린 뒤에는 모두 다시 로그인합니다.\n")
    db.log(con(), g.user, "데이터 백업 받음")
    con().commit()
    return send_file(io.BytesIO(buf.getvalue()), mimetype="application/zip", as_attachment=True,
                     download_name=f"포털백업_{time.strftime('%Y%m%d_%H%M')}.zip")


# ------------------------------------------------------------------ 📘 부서 매뉴얼 (같은 부서면 누구나 올리고 고침, 승인 없음)
# 전체 관리자는 모든 부서를 볼 수 있다 (관리용). 다른 부서 매뉴얼은 '없는 매뉴얼'과 똑같이 응답해 있는지도 알 수 없게 한다.

def _manual(mid: int) -> dict:
    r = con().execute("SELECT * FROM manuals WHERE id=? AND deleted=0", (mid,)).fetchone()
    if not r or (g.user["role"] != "admin" and r["dept_id"] != g.user["dept_id"]):
        raise PortalError("매뉴얼을 찾을 수 없습니다.", 404)
    return dict(r)


def _uname(uid) -> str:
    r = con().execute("SELECT name FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    return r["name"] if r else "-"


def _can_delete(m: dict) -> bool:
    u = g.user
    return u["role"] == "admin" or (u["role"] == "manager" and u["dept_id"] == m["dept_id"]) or m["created_by"] == u["id"]


def _clean_title(t: str) -> str:
    t = " ".join(str(t or "").split())
    if not t:
        raise PortalError("매뉴얼 제목을 입력하세요.")
    return t[:100]


def _clean_note(n) -> str:
    return " ".join(str(n or "").split())[:200]


def _read_file() -> dict:
    f = request.files.get("file")
    if not f or not f.filename:
        raise PortalError("올릴 파일을 고르세요.")
    try:
        pkg = mstore.read_upload(f.filename, f.read())
    except mstore.BadFile as e:
        raise PortalError(str(e))
    pkg["filename"] = Path(f.filename).stem
    return pkg


def _check_base(m: dict, base) -> None:
    """동시에 고친 경우: 내가 열었던 버전이 지금 버전이 아니면 덮어쓰지 않고 알려 준다."""
    try:
        base = int(base)
    except (TypeError, ValueError):
        raise PortalError("버전 정보가 없습니다. 화면을 새로 고친 뒤 다시 하세요.")
    if base != m["version"]:
        v = con().execute("SELECT * FROM manual_versions WHERE manual_id=? AND version=?", (m["id"], m["version"])).fetchone()
        who = _uname(v["created_by"]) if v else "-"
        raise PortalError(f"그 사이에 {who}님이 먼저 고쳤습니다 (v{m['version']}, {v['created_at'] if v else ''}). "
                          "내 수정 내용을 따로 복사해 두고, 최신 내용을 불러와 다시 고치세요.", 409)


def _add_version(m: dict, how: str, note: str, title: str | None = None) -> int:
    """새 버전 번호를 매기고 DB에 남긴다 (파일은 부르는 쪽이 먼저 저장). 새 버전 번호를 돌려줌."""
    c = con()
    ver = m["version"] + 1
    md = mstore.read_md(m["id"], ver)
    pdf = mstore.has_pdf(m["id"], ver)
    title = title or m["title"]
    c.execute("INSERT INTO manual_versions (manual_id, version, how, note, title, has_md, has_pdf, created_by, created_at) "
              "VALUES (?,?,?,?,?,?,?,?,?)", (m["id"], ver, how, note, title, int(md is not None), int(pdf), g.user["id"], db.now()))
    c.execute("UPDATE manuals SET version=?, title=?, has_md=?, has_pdf=?, steps=?, search=?, updated_by=?, updated_at=? WHERE id=?",
              (ver, title, int(md is not None), int(pdf), mstore.steps_of(md), (md or "")[:200000], g.user["id"], db.now(), m["id"]))
    return ver


def _list_item(r) -> dict:
    d = dict(r)
    d.pop("search", None)
    d["has_md"], d["has_pdf"] = bool(d["has_md"]), bool(d["has_pdf"])
    return d


@app.get("/api/manuals")
@need()
def manual_list():
    q = (request.args.get("q") or "").strip()
    sql = ("SELECT m.*, d.name AS dept_name, u.name AS updated_name FROM manuals m JOIN departments d ON d.id=m.dept_id "
           "LEFT JOIN users u ON u.id=m.updated_by WHERE m.deleted=0")
    args: list = []
    if g.user["role"] == "admin":
        if request.args.get("dept"):
            sql += " AND m.dept_id=?"
            args.append(int(request.args["dept"]))
    else:
        sql += " AND m.dept_id=?"
        args.append(g.user["dept_id"])
    if q:
        sql += " AND (m.title LIKE ? OR m.search LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    rows = con().execute(sql + " ORDER BY m.updated_at DESC LIMIT 500", args).fetchall()
    return jsonify([_list_item(r) for r in rows])


@app.post("/api/manuals")
@need()
def manual_upload():
    pkg = _read_file()
    if g.user["role"] == "admin":
        dept = dept_exists(request.form.get("dept_id"))
    elif g.user["dept_id"]:
        dept = g.user["dept_id"]
    else:
        raise PortalError("부서가 정해지지 않은 계정은 매뉴얼을 올릴 수 없습니다.")
    title = _clean_title(request.form.get("title") or pkg["title"] or pkg["filename"])
    c = con()
    cur = c.execute("INSERT INTO manuals (dept_id, title, source, version, created_by, created_at, updated_by, updated_at) "
                    "VALUES (?,?,?,0,?,?,?,?)", (dept, title, pkg["source"], g.user["id"], db.now(), g.user["id"], db.now()))
    m = dict(c.execute("SELECT * FROM manuals WHERE id=?", (cur.lastrowid,)).fetchone())
    mstore.save_version(m["id"], 1, pkg["md"], pkg["pdf"], pkg["images"])
    _add_version(m, "올림", _clean_note(request.form.get("note")), title)
    db.log(c, g.user, "매뉴얼 올림", title, "PDF" if pkg["kind"] == "pdf" else f"묶음 (사진 {len(pkg['images'])}장)", dept_id=dept)
    c.commit()
    return jsonify(ok=True, id=m["id"])


@app.get("/api/manuals/<int:mid>")
@need()
def manual_detail(mid: int):
    m = _manual(mid)
    c = con()
    c.execute("UPDATE manuals SET views=views+1 WHERE id=?", (mid,))
    db.log(c, g.user, "매뉴얼 열람", m["title"], f"v{m['version']}", dept_id=m["dept_id"])
    c.commit()
    md = mstore.read_md(mid, m["version"])
    vers = c.execute("SELECT v.*, u.name AS by_name FROM manual_versions v LEFT JOIN users u ON u.id=v.created_by "
                     "WHERE manual_id=? ORDER BY version DESC", (mid,)).fetchall()
    dept = c.execute("SELECT name FROM departments WHERE id=?", (m["dept_id"],)).fetchone()["name"]
    return jsonify({**_list_item(m), "dept_name": dept, "md": md, "html": mstore.render(md, mid, m["version"]) if md else "",
                    "created_name": _uname(m["created_by"]), "updated_name": _uname(m["updated_by"]),
                    "can_delete": _can_delete(m), "versions": [dict(v) for v in vers]})


@app.get("/api/manuals/<int:mid>/versions/<int:ver>")
@need()
def manual_version_view(mid: int, ver: int):
    m = _manual(mid)
    v = con().execute("SELECT * FROM manual_versions WHERE manual_id=? AND version=?", (mid, ver)).fetchone()
    if not v:
        raise PortalError("없는 버전입니다.", 404)
    md = mstore.read_md(mid, ver)
    return jsonify(version=ver, title=v["title"] or m["title"], html=mstore.render(md, mid, ver) if md else "",
                   has_pdf=mstore.has_pdf(mid, ver))


@app.put("/api/manuals/<int:mid>")
@need()
def manual_edit(mid: int):
    """글 고치기(새 버전) 또는 제목만 바꾸기. base_version으로 동시 수정을 막는다."""
    m = _manual(mid)
    b = body()
    c = con()
    title = _clean_title(b.get("title", m["title"]))
    if b.get("md") is None:   # 제목만
        if title != m["title"]:
            c.execute("UPDATE manuals SET title=?, updated_by=?, updated_at=? WHERE id=?", (title, g.user["id"], db.now(), mid))
            db.log(c, g.user, "매뉴얼 제목 변경", f"{m['title']} → {title}", dept_id=m["dept_id"])
            c.commit()
        return jsonify(ok=True, version=m["version"])
    _check_base(m, b.get("base_version"))
    md = str(b.get("md"))
    if not md.strip():
        raise PortalError("빈 매뉴얼은 저장할 수 없습니다.")
    if len(md.encode("utf-8")) > mstore.MAX_MD:
        raise PortalError("매뉴얼 글이 너무 깁니다.")
    if md == (mstore.read_md(mid, m["version"]) or "") and title == m["title"]:
        return jsonify(ok=True, version=m["version"], unchanged=True)
    # 사진은 그대로 가져가고, PDF는 글이 바뀌어 맞지 않으므로 빼 둔다 (인쇄 화면에서 새로 PDF 저장)
    mstore.save_version(mid, m["version"] + 1, md, None, copy_images_from=m["version"])
    ver = _add_version(m, "글 수정", _clean_note(b.get("note")), title)
    db.log(c, g.user, "매뉴얼 수정", title, f"v{ver}" + (f" · {_clean_note(b.get('note'))}" if b.get("note") else ""), dept_id=m["dept_id"])
    c.commit()
    return jsonify(ok=True, version=ver)


@app.post("/api/manuals/<int:mid>/file")
@need()
def manual_replace_file(mid: int):
    """새 파일로 바꾸기 (새 버전)."""
    m = _manual(mid)
    _check_base(m, request.form.get("base_version"))
    pkg = _read_file()
    mstore.save_version(mid, m["version"] + 1, pkg["md"], pkg["pdf"], pkg["images"])
    c = con()
    ver = _add_version(m, "새 파일", _clean_note(request.form.get("note")))
    db.log(c, g.user, "매뉴얼 새 파일", m["title"], f"v{ver}", dept_id=m["dept_id"])
    c.commit()
    return jsonify(ok=True, version=ver)


@app.post("/api/manuals/<int:mid>/restore")
@need()
def manual_restore(mid: int):
    """예전 버전으로 되돌리기 — 그 버전을 복사해 새 버전으로 만든다 (중간 기록은 지우지 않음)."""
    m = _manual(mid)
    b = body()
    _check_base(m, b.get("base_version"))
    c = con()
    src = c.execute("SELECT * FROM manual_versions WHERE manual_id=? AND version=?", (mid, int(b.get("version", 0)))).fetchone()
    if not src or src["version"] == m["version"]:
        raise PortalError("되돌릴 버전을 고르세요.")
    mstore.copy_version(mid, src["version"], m["version"] + 1)
    ver = _add_version(m, f"v{src['version']}로 되돌림", "", src["title"] or m["title"])
    db.log(c, g.user, "매뉴얼 되돌림", m["title"], f"v{src['version']} → v{ver}", dept_id=m["dept_id"])
    c.commit()
    return jsonify(ok=True, version=ver)


@app.delete("/api/manuals/<int:mid>")
@need()
def manual_delete(mid: int):
    m = _manual(mid)
    if not _can_delete(m):
        raise PortalError("매뉴얼은 올린 사람이나 부서 관리자만 지울 수 있습니다.", 403)
    c = con()
    c.execute("UPDATE manuals SET deleted=1, deleted_by=?, deleted_at=? WHERE id=?", (g.user["id"], db.now(), mid))
    db.log(c, g.user, "매뉴얼 지움", m["title"], dept_id=m["dept_id"])
    c.commit()
    return jsonify(ok=True)


@app.get("/api/manuals/<int:mid>/v/<int:ver>/images/<path:sub>")
@need()
def manual_image(mid: int, ver: int, sub: str):
    _manual(mid)
    p = mstore.file_path(mid, ver, "images/" + sub)
    if not p or p.suffix.lower() not in mstore.IMG_EXT:
        raise PortalError("사진이 없습니다.", 404)
    return send_file(p, mimetype=mstore.IMG_EXT[p.suffix.lower()], max_age=3600)


@app.get("/api/manuals/<int:mid>/v/<int:ver>/pdf")
@need()
def manual_pdf(mid: int, ver: int):
    m = _manual(mid)
    p = mstore.file_path(mid, ver, "manual.pdf")
    if not p:
        raise PortalError("이 버전에는 PDF가 없습니다.", 404)
    return send_file(p, mimetype="application/pdf", as_attachment=bool(request.args.get("download")),
                     download_name=f"{_safe(m['title'])}_v{ver}.pdf")


@app.get("/api/manuals/<int:mid>/download")
@need()
def manual_download(mid: int):
    m = _manual(mid)
    db.log(con(), g.user, "매뉴얼 내려받음", m["title"], f"v{m['version']}", dept_id=m["dept_id"])
    con().commit()
    return send_file(io.BytesIO(mstore.package_zip(mid, m["version"], m["title"])), mimetype="application/zip",
                     as_attachment=True, download_name=f"{_safe(m['title'])}_v{m['version']}.zip")


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "매뉴얼"


@app.get("/manuals/<int:mid>/print")
def manual_print(mid: int):
    """인쇄·PDF 저장용 화면 (브라우저의 인쇄 → 'PDF로 저장'). 로그인한 같은 부서만."""
    u = me()
    if not u or u["must_change_pw"]:
        return "로그인이 필요합니다.", 401
    g.user = u
    try:
        m = _manual(mid)
    except PortalError as e:
        return str(e), e.code
    md = mstore.read_md(mid, m["version"])
    if md is None:
        return "글이 없는 매뉴얼(PDF만)은 PDF를 그대로 내려받으세요.", 404
    import html as h
    body_html = mstore.render(md, mid, m["version"])
    return (f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>{h.escape(m['title'])}</title>"
            f"<link rel='stylesheet' href='/static/print.css'></head><body>"
            f"<div class='bar'><button id='print'>🖨 인쇄 · PDF로 저장</button><span>인쇄 창에서 대상을 'PDF로 저장'으로 고르면 PDF 파일이 됩니다.</span></div>"
            f"<p class='meta'>{h.escape(m['title'])} · v{m['version']} · {h.escape(db.now()[:10])} 인쇄</p>"
            f"<article>{body_html}</article><script src='/static/print.js'></script></body></html>")


# ------------------------------------------------------------------ 실행

def main() -> None:
    ap = argparse.ArgumentParser(description="부서 매뉴얼 포털")
    ap.add_argument("--host", default=os.getenv("PORTAL_HOST", "127.0.0.1"),
                    help="0.0.0.0이면 같은 사내망의 다른 PC에서도 접속 (기본: 이 PC에서만)")
    ap.add_argument("--port", type=int, default=int(os.getenv("PORTAL_PORT", "8100")))
    a = ap.parse_args()
    print(f"부서 매뉴얼 포털: http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{a.port}"
          + ("  (다른 PC에서도 접속 가능)" if a.host == "0.0.0.0" else "  (이 PC에서만 접속)"))
    print(f"데이터 폴더: {db.DATA}")
    app.run(host=a.host, port=a.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
