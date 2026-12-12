"""潜忆访问统计（只读：读 Caddy 日志和本地数据库，不改任何东西）.

用法:
    python stats.py                # 最近 14 天
    python stats.py --days 30      # 最近 30 天
    python stats.py --all          # 全部有记录的日子
    python stats.py --log 路径     # 指定日志文件或通配符，默认 /var/log/caddy/access*.log

说明:
    - Caddy 日志按 UTC 记录，这里统一换算成北京时间（UTC+8）再分天
    - 页面PV：只数 uri 为 "/" 的请求，也就是真打开了首页的次数
    - 独立IP：首页请求的来源 IP 去重，最接近「多少人来了」这个数
    - 总请求：含 /api 调用和静态资源，一个人打开页面会算好几条，所以总比人数大
    - 日志轮转后产生的 access-xxxx.log 会一起读进来
"""

import glob
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

BASE = Path(__file__).resolve().parent
DB = BASE / "data" / "qianyi.db"
DEFAULT_LOG = "/var/log/caddy/access*.log"
TZ = timezone(timedelta(hours=8))
COL = 10


def dwidth(text: str) -> int:
    """按终端显示宽度算长度，中文占两格。"""
    return sum(2 if ord(c) > 0x2E80 else 1 for c in text)


def cell(text: str, width: int = COL, right: bool = False) -> str:
    gap = max(0, width - dwidth(text))
    return (" " * gap + text) if right else (text + " " * gap)


def read_logs(pattern: str):
    files = sorted(glob.glob(pattern))
    days = defaultdict(lambda: {"pv": 0, "ips": set(), "req": 0, "codes": defaultdict(int)})
    bad = 0
    first = last = None
    for path in files:
        try:
            handle = open(path, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    bad += 1
                    continue
                ts = row.get("ts")
                req = row.get("request") or {}
                if not ts or not req:
                    continue
                try:
                    moment = datetime.fromtimestamp(float(ts), TZ)
                except (TypeError, ValueError, OSError, OverflowError):
                    continue
                if first is None or moment < first:
                    first = moment
                if last is None or moment > last:
                    last = moment
                day = moment.strftime("%m-%d")
                ip = req.get("client_ip") or req.get("remote_ip") or "-"
                rec = days[day]
                rec["req"] += 1
                if req.get("uri") == "/":
                    rec["pv"] += 1
                    rec["ips"].add(ip)
                    rec["codes"][row.get("status")] += 1
    return days, files, bad, first, last


def read_signups(db_path: Path = DB):
    """返回 (按天注册数, 库是否存在)。"""
    out = defaultdict(int)
    if not db_path.exists():
        return out, False
    try:
        # 路径里的中文和 # 必须编码，否则 SQLite 会按 URI 规则截断
        uri = "file:" + quote(db_path.resolve().as_posix(), safe="/:") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return out, False
    try:
        for (created,) in conn.execute("SELECT created_at FROM users"):
            try:
                moment = datetime.fromisoformat(created)
            except (TypeError, ValueError):
                continue
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            out[moment.astimezone(TZ).strftime("%m-%d")] += 1
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return out, True


def main():
    args = sys.argv[1:]
    if "-h" in args or "--help" in args:
        print(__doc__)
        return
    pattern = DEFAULT_LOG
    db_path = DB
    limit = 14
    if "--log" in args:
        idx = args.index("--log")
        if idx + 1 < len(args):
            pattern = args[idx + 1]
    if "--db" in args:
        idx = args.index("--db")
        if idx + 1 < len(args):
            db_path = Path(args[idx + 1])
    if "--all" in args:
        limit = 0
    elif "--days" in args:
        idx = args.index("--days")
        if idx + 1 < len(args) and args[idx + 1].isdigit():
            limit = int(args[idx + 1])

    days, files, bad, first, last = read_logs(pattern)
    signups, has_db = read_signups(db_path)

    if not files:
        print(f"找不到日志：{pattern}")
        print("检查 Caddyfile 里有没有 log { output file ... } 那一段，或换 --log 指定路径。")
        return
    if not days:
        print(f"读了 {len(files)} 个日志文件，里面没有有效请求记录。")
        print("可能是还没人访问，或者日志刚打开还没写进请求。")
        return

    log_days = set(days)
    keys = sorted(log_days | set(signups))
    blank = {"pv": 0, "ips": set(), "req": 0, "codes": defaultdict(int)}
    ordered = [(k, days[k] if k in log_days else blank) for k in keys]
    if limit:
        ordered = ordered[-limit:]

    total_pv = sum(rec["pv"] for _, rec in ordered)
    total_req = sum(rec["req"] for _, rec in ordered)
    total_sign = sum(signups.get(k, 0) for k, _ in ordered)
    union_ips = set()
    for _, rec in ordered:
        union_ips |= rec["ips"]

    print(f"日志时间范围：{first:%m-%d %H:%M} ~ {last:%m-%d %H:%M}（北京时间，{len(files)} 个文件）")
    print(f"有日志的 {len(log_days)} 天，共 {total_req} 条请求"
          + (f"（有 {bad} 行解析失败）" if bad else "") + "\n")
    print(cell("日期") + cell("页面PV", right=True) + cell("独立IP", right=True)
          + cell("总请求", right=True) + cell("新注册", right=True))
    print("-" * (COL * 5))

    for day, rec in ordered:
        print(cell(day) + cell(str(rec["pv"]), right=True)
              + cell(str(len(rec["ips"])), right=True)
              + cell(str(rec["req"]), right=True)
              + cell(str(signups.get(day, 0)), right=True))

    print("-" * (COL * 5))
    print(cell("合计") + cell(str(total_pv), right=True)
          + cell(str(len(union_ips)), right=True)
          + cell(str(total_req), right=True)
          + cell(str(total_sign), right=True))

    if not has_db:
        print(f"\n注意：没找到数据库 {db_path}，注册数一列显示 0。")
    else:
        print("\n独立IP 是近似值：校园网/公司出口会合成一条，手机切网会拆成两条，爬虫也混在里面。")
        print("真要判断需求，看「新注册」，那才是真动手的人。")

    start_day = first.strftime("%m-%d")
    blind = [day for day, _ in ordered if day not in log_days and day < start_day]
    if blind:
        print(f"\n注意：{'、'.join(blind)} 早于日志开始记录的 {start_day}，"
              "这几天的 PV 恒为 0，不代表没人访问。")


if __name__ == "__main__":
    main()
