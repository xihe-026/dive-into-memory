"""潜忆 Dive into Memory — 账号数据层（sqlite3，仅标准库）.

四张表：users / sessions / photo_owners / profiles。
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

# 默认档案名：老照片、没传档案的上传，统一落这里
DEFAULT_PROFILE = "生活"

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

            CREATE TABLE IF NOT EXISTS profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(user_id, name),
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            """
        )
        _migrate_profiles(conn)


def _migrate_profiles(conn) -> None:
    """老库升级：photo_owners 补 profile 列，老照片归「生活」，每个用户补一个「生活」档案.

    幂等：列已存在就只做「补档案」这一步，不会重复迁移老数据。
    """
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(photo_owners)")}
    if "profile" not in cols:
        conn.execute(
            "ALTER TABLE photo_owners ADD COLUMN profile TEXT NOT NULL DEFAULT ''"
        )
        # 升级前没有档案概念：这些照片一律归「生活」，等于过去的行为
        conn.execute(
            "UPDATE photo_owners SET profile = ? WHERE profile IS NULL OR profile = ''",
            (DEFAULT_PROFILE,),
        )
    # 每个已有用户至少有一个「生活」：否则跨设备拉到的档案列表是空的
    conn.execute(
        "INSERT OR IGNORE INTO profiles (user_id, name, created_at) SELECT id, ?, ? FROM users",
        (DEFAULT_PROFILE, _now()),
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


def set_photo_owner(filename: str, user_id: int, caption: str = "", ocr_text: str = "",
                    profile: str = DEFAULT_PROFILE) -> None:
    """登记照片归属；同一文件重复登记时覆盖（profile 也一起覆盖）."""
    with _db() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO photo_owners
                (filename, user_id, caption, ocr_text, profile, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (filename, user_id, caption, ocr_text, profile or DEFAULT_PROFILE, _now()),
        )


def get_owner(filename: str):
    """取单张照片的归属行；无记录返回 None（即历史老照片）."""
    with _db() as conn:
        return conn.execute(
            "SELECT filename, user_id, caption, ocr_text, profile, created_at "
            "FROM photo_owners WHERE filename = ?",
            (filename,),
        ).fetchone()


def get_all_owners() -> dict[str, dict]:
    """一次性取全部归属，返回 {filename: {"user_id": int, "profile": str}}."""
    with _db() as conn:
        rows = conn.execute("SELECT filename, user_id, profile FROM photo_owners").fetchall()
    return {
        row["filename"]: {
            "user_id": int(row["user_id"]),
            "profile": row["profile"] or DEFAULT_PROFILE,
        }
        for row in rows
    }


def delete_photo_owner(filename: str) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM photo_owners WHERE filename = ?", (filename,))


# —— 档案（分类）：跟着账号走，换设备也能拉回来 ——

def list_profiles(user_id: int) -> list[str]:
    """取某用户的档案名，按创建时间排序."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT name FROM profiles WHERE user_id = ? ORDER BY id ASC", (user_id,)
        ).fetchall()
    return [row["name"] for row in rows]


def ensure_profile(user_id: int, name: str) -> None:
    """档案不存在就建一个（重名静默忽略）."""
    name = (name or "").strip()
    if not name:
        return
    with _db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO profiles (user_id, name, created_at) VALUES (?, ?, ?)",
            (user_id, name, _now()),
        )


def delete_profile(user_id: int, name: str) -> int:
    """删档案；该档案下的照片不删，退回「生活」。返回退回的照片数."""
    name = (name or "").strip()
    if not name or name == DEFAULT_PROFILE:
        return 0   # 「生活」是兜底档案，不允许删
    with _db() as conn:
        cur = conn.execute(
            "UPDATE photo_owners SET profile = ? WHERE user_id = ? AND profile = ?",
            (DEFAULT_PROFILE, user_id, name),
        )
        moved = cur.rowcount or 0
        conn.execute("DELETE FROM profiles WHERE user_id = ? AND name = ?", (user_id, name))
        conn.execute(
            "INSERT OR IGNORE INTO profiles (user_id, name, created_at) VALUES (?, ?, ?)",
            (user_id, DEFAULT_PROFILE, _now()),
        )
    return moved


def rename_profile(user_id: int, old: str, new: str) -> bool:
    """档案改名；新旧同名、新名已存在、改的是「生活」，都返回 False."""
    old = (old or "").strip()
    new = (new or "").strip()
    if not old or not new or old == new or old == DEFAULT_PROFILE:
        return False
    with _db() as conn:
        exists = conn.execute(
            "SELECT 1 FROM profiles WHERE user_id = ? AND name = ?", (user_id, new)
        ).fetchone()
        if exists:
            return False
        conn.execute(
            "UPDATE profiles SET name = ? WHERE user_id = ? AND name = ?", (new, user_id, old)
        )
        conn.execute(
            "UPDATE photo_owners SET profile = ? WHERE user_id = ? AND profile = ?",
            (new, user_id, old),
        )
    return True


def set_photo_profile(user_id: int, filename: str, profile: str) -> bool:
    """把某张已有照片挪到指定档案；照片不属于该用户时返回 False.

    专供「老设备把本地分类推上服务器」用，绝不改别人和自己的归属关系。
    """
    profile = (profile or "").strip() or DEFAULT_PROFILE
    with _db() as conn:
        cur = conn.execute(
            "UPDATE photo_owners SET profile = ? WHERE filename = ? AND user_id = ?",
            (profile, filename, user_id),
        )
        if not cur.rowcount:
            return False
        conn.execute(
            "INSERT OR IGNORE INTO profiles (user_id, name, created_at) VALUES (?, ?, ?)",
            (user_id, profile, _now()),
        )
    return True
