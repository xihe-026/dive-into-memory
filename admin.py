"""潜忆账号管理（运维脚本，直接连 data/qianyi.db，不经过服务）.

用法:
    python admin.py list
    python admin.py passwd <账号> <新密码>
    python admin.py kick   <账号>
    python admin.py delete <账号>          # 会二次确认
    python admin.py delete <账号> --with-files   # 连图片文件一起删

说明:
    - 不用停服务，都是短事务
    - delete 默认不动 photos/ 里的图片文件，只抹掉归属
    - passwd / kick 会清掉该账号全部登录态
"""

import hashlib
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

DB = Path(__file__).resolve().parent / "data" / "qianyi.db"
PHOTOS = Path(__file__).resolve().parent / "photos"
ROUNDS = 200000


def conn():
    if not DB.exists():
        print(f"找不到数据库：{DB}")
        sys.exit(1)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def uid_of(c, name):
    row = c.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()
    if not row:
        print(f"没有账号「{name}」")
        sys.exit(1)
    return int(row["id"])


def active_sessions(c, uid):
    now = datetime.now(timezone.utc)
    n = 0
    for r in c.execute("SELECT expires_at FROM sessions WHERE user_id = ?", (uid,)):
        try:
            if datetime.fromisoformat(r["expires_at"]) > now:
                n += 1
        except Exception:
            pass
    return n


def cmd_list():
    c = conn()
    rows = c.execute("SELECT id, username, created_at FROM users ORDER BY id").fetchall()
    if not rows:
        print("还没有任何账号")
        return
    print(f"共 {len(rows)} 个账号\n")
    print(f"{'ID':>4}  {'账号':<14}{'注册':<12}{'照片':>5}{'档案':>5}{'在线':>5}  档案名")
    print("-" * 76)
    total = 0
    for r in rows:
        uid = int(r["id"])
        photos = c.execute(
            "SELECT COUNT(*) FROM photo_owners WHERE user_id = ?", (uid,)
        ).fetchone()[0]
        names = [
            x["name"]
            for x in c.execute(
                "SELECT name FROM profiles WHERE user_id = ? ORDER BY id", (uid,)
            )
        ]
        total += photos
        day = (r["created_at"] or "")[:10]
        print(
            f"{uid:>4}  {r['username']:<14}{day:<12}{photos:>5}{len(names):>5}"
            f"{active_sessions(c, uid):>5}  {'、'.join(names) or '(空)'}"
        )
    print("-" * 76)
    unowned = 0
    if PHOTOS.is_dir():
        owned = {
            x["filename"]
            for x in c.execute("SELECT filename FROM photo_owners")
        }
        unowned = len([p for p in PHOTOS.iterdir() if p.is_file() and p.name not in owned])
    print(f"有主照片 {total} 张；无主历史照片 {unowned} 个（所有账号都能看到）")
    c.close()


def cmd_passwd(name, newpass):
    if len(newpass) < 6:
        print("密码至少 6 位")
        sys.exit(1)
    c = conn()
    uid = uid_of(c, name)
    salt = os.urandom(16)
    h = hashlib.pbkdf2_hmac("sha256", newpass.encode("utf-8"), salt, ROUNDS).hex()
    c.execute("UPDATE users SET pass_hash = ?, salt = ? WHERE id = ?", (h, salt.hex(), uid))
    n = c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,)).rowcount
    c.commit()
    c.close()
    print(f"「{name}」密码已重置，{n} 条登录态已作废")


def cmd_kick(name):
    c = conn()
    uid = uid_of(c, name)
    n = c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,)).rowcount
    c.commit()
    c.close()
    print(f"「{name}」已踢下线（清掉 {n} 条登录态）")


def cmd_delete(name, with_files=False):
    c = conn()
    uid = uid_of(c, name)
    files = [
        x["filename"]
        for x in c.execute("SELECT filename FROM photo_owners WHERE user_id = ?", (uid,))
    ]
    names = [
        x["name"]
        for x in c.execute("SELECT name FROM profiles WHERE user_id = ? ORDER BY id", (uid,))
    ]
    print(f"账号：{name}（ID {uid}）")
    print(f"档案：{'、'.join(names) or '(空)'}")
    print(f"归属照片：{len(files)} 张")
    for f in files[:10]:
        print(f"  - {f}")
    if len(files) > 10:
        print(f"  ... 另有 {len(files) - 10} 张")
    if with_files:
        print("!! 图片文件会被一并删除，不可恢复 !!")
    else:
        print("图片文件保留在 photos/ 里，会变成「无主照片」，所有账号可见")
    if input("确认删除？输入 yes 继续: ").strip().lower() != "yes":
        print("已取消")
        c.close()
        return
    for t in ("photo_owners", "profiles", "sessions"):
        c.execute(f"DELETE FROM {t} WHERE user_id = ?", (uid,))
    c.execute("DELETE FROM users WHERE id = ?", (uid,))
    c.commit()
    c.close()
    removed = 0
    if with_files:
        for f in files:
            p = PHOTOS / f
            if p.exists():
                p.unlink()
                removed += 1
    print(f"已删除「{name}」" + (f"，同时删除 {removed} 个图片文件" if with_files else ""))


USAGE = __doc__


def main():
    args = sys.argv[1:]
    if not args or args[0] == "list":
        cmd_list()
    elif args[0] == "passwd" and len(args) >= 3:
        cmd_passwd(args[1], args[2])
    elif args[0] == "kick" and len(args) >= 2:
        cmd_kick(args[1])
    elif args[0] == "delete" and len(args) >= 2:
        cmd_delete(args[1], "--with-files" in args[2:])
    else:
        print(USAGE)


if __name__ == "__main__":
    main()
