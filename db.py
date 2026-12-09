"""潜忆 Dive into Memory — 账号数据层（sqlite3，仅标准库）.

三张表：users / sessions / photo_owners。
所有 SQL 一律使用 ? 参数化占位，不做字符串拼接。
"""

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "qianyi.db"

# 登录态有效期（天）
SESSION_DAYS = 30

# 代号：2–24 位中英文、数字、下划线
USERNAME_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9_]{2,24}$")

PBKDF2_ROUNDS = 200000


def _now() -> str:
    """统一使用 UTC ISO8601（带 +00:00），写入与比较同一套时钟."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_conn() -> sqlite3.Connection:
    """打开数据库连接；data 目录不存在时自动创建."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def _db():
    """短连接上下文：成功提交，最后一定关闭."""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """建表（幂等，可重复调用）."""
    with _db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                pass_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS photo_owners (
                filename TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                caption TEXT,
                ocr_text TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            """
        )


def valid_username(username: str) -> bool:
    return bool(USERNAME_RE.match(username or ""))


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    """返回 (pass_hash_hex, salt_hex)；不提供盐时随机生成 16 字节."""
    salt = bytes.fromhex(salt_hex) if salt_hex else os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return digest.hex(), salt.hex()


def verify_password(password: str, salt_hex: str, pass_hash: str) -> bool:
    """定长比对，避免计时侧信道."""
    digest, _ = hash_password(password, salt_hex)
    return hmac.compare_digest(digest, pass_hash)


def create_user(username: str, password: str) -> int:
    """新建用户并返回 id；重名时抛 sqlite3.IntegrityError."""
    pass_hash, salt = hash_password(password)
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO users (username, pass_hash, salt, created_at) VALUES (?, ?, ?, ?)",
            (username, pass_hash, salt, _now()),
        )
        return int(cur.lastrowid)


def get_user(username: str):
    """按代号取用户行；不存在返回 None."""
    with _db() as conn:
        return conn.execute(
            "SELECT id, username, pass_hash, salt, created_at FROM users WHERE username = ?",
            (username,),
        ).fetchone()


def create_session(user_id: int) -> str:
    """签发 30 天有效的会话 token（时间一律 UTC）."""
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    with _db() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (
                token,
                user_id,
                now.isoformat(timespec="seconds"),
                (now + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds"),
            ),
        )
    return token


def get_session_user(token: str) -> dict | None:
    """按 token 取用户；无效或过期返回 None（过期的顺手清掉）."""
    if not token:
        return None
    with _db() as conn:
        row = conn.execute(
            """
            SELECT s.expires_at AS expires_at, u.id AS id, u.username AS username
            FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token = ?
            """,
            (token,),
        ).fetchone()
        if row is None:
            return None
        expires = datetime.fromisoformat(row["expires_at"])
        # 兼容历史可能写入的无时区字符串：一律按 UTC 解释
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            return None
        return {"id": int(row["id"]), "username": row["username"]}


def delete_session(token: str) -> None:
    if not token:
        return
    with _db() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def set_photo_owner(filename: str, user_id: int, caption: str = "", ocr_text: str = "") -> None:
    """登记照片归属；同一文件重复登记时覆盖."""
    with _db() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO photo_owners
                (filename, user_id, caption, ocr_text, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (filename, user_id, caption, ocr_text, _now()),
        )


def get_owner(filename: str):
    """取单张照片的归属行；无记录返回 None（即历史老照片）."""
    with _db() as conn:
        return conn.execute(
            "SELECT filename, user_id, caption, ocr_text, created_at FROM photo_owners WHERE filename = ?",
            (filename,),
        ).fetchone()


def get_all_owners() -> dict[str, int]:
    """一次性取全部归属，返回 {filename: user_id}."""
    with _db() as conn:
        rows = conn.execute("SELECT filename, user_id FROM photo_owners").fetchall()
    return {row["filename"]: int(row["user_id"]) for row in rows}


def delete_photo_owner(filename: str) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM photo_owners WHERE filename = ?", (filename,))
