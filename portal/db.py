"""포털 DB (SQLite, 파일 하나). 데이터 폴더는 PORTAL_DATA (기본: 프로젝트/portal_data, Docker에서는 /data).

표:
  departments  부서
  users        계정 — role: admin(전체 관리자) / manager(부서 관리자) / member(부서원)
  audit        기록 (로그인·계정·부서 변경, 매뉴얼 올림·수정·되돌림·삭제·열람)
  manuals          부서 매뉴얼 (현재 버전·제목·검색용 글)
  manual_versions  버전마다 누가·언제·어떻게(올림/새 파일/글 수정/되돌림) 바꿨는지 — 파일은 manuals.py가 버전 폴더에 보관
"""
import os
import secrets
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("PORTAL_DATA") or ROOT / "portal_data")

SCHEMA = """
CREATE TABLE IF NOT EXISTS departments (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin', 'manager', 'member')),
  dept_id INTEGER REFERENCES departments(id),
  active INTEGER NOT NULL DEFAULT 1,
  must_change_pw INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  last_login TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,
  user_id INTEGER,
  username TEXT,
  dept_id INTEGER,
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS audit_dept ON audit (dept_id, at);
CREATE TABLE IF NOT EXISTS manuals (
  id INTEGER PRIMARY KEY,
  dept_id INTEGER NOT NULL REFERENCES departments(id),
  title TEXT NOT NULL,
  source TEXT,
  version INTEGER NOT NULL DEFAULT 1,
  has_md INTEGER NOT NULL DEFAULT 0,
  has_pdf INTEGER NOT NULL DEFAULT 0,
  steps INTEGER NOT NULL DEFAULT 0,
  search TEXT,
  views INTEGER NOT NULL DEFAULT 0,
  created_by INTEGER, created_at TEXT NOT NULL,
  updated_by INTEGER, updated_at TEXT NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, deleted_by INTEGER, deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS manuals_dept ON manuals (dept_id, deleted, updated_at);
CREATE TABLE IF NOT EXISTS manual_versions (
  id INTEGER PRIMARY KEY,
  manual_id INTEGER NOT NULL REFERENCES manuals(id),
  version INTEGER NOT NULL,
  how TEXT NOT NULL,
  note TEXT,
  title TEXT,
  has_md INTEGER NOT NULL DEFAULT 0,
  has_pdf INTEGER NOT NULL DEFAULT 0,
  created_by INTEGER, created_at TEXT NOT NULL,
  UNIQUE (manual_id, version)
);
"""


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DATA / "portal.db", timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")   # 여러 사람이 동시에 읽어도 막히지 않게
    return con


def init() -> None:
    with connect() as con:
        con.executescript(SCHEMA)


def secret_key() -> bytes:
    """로그인 쿠키 서명용 비밀 키 (처음 실행할 때 만들어 데이터 폴더에 보관)."""
    DATA.mkdir(parents=True, exist_ok=True)
    p = DATA / "secret.key"
    if not p.exists():
        p.write_bytes(secrets.token_bytes(32))
    return p.read_bytes()


def log(con: sqlite3.Connection, user: dict | None, action: str, target: str = "", detail: str = "",
        dept_id: int | None = None) -> None:
    con.execute("INSERT INTO audit (at, user_id, username, dept_id, action, target, detail) VALUES (?,?,?,?,?,?,?)",
                (now(), user["id"] if user else None, user["username"] if user else None,
                 dept_id if dept_id is not None else (user or {}).get("dept_id"), action, target, detail))
