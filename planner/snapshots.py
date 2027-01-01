"""Private, verified SQLite snapshots. No in-place restore or automatic removal."""
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import file_digest
import json
import logging
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management.base import CommandError
from django.utils import timezone

PLANNER = "planner.sqlite3"
STATS = "stats.sqlite3"
REQUIRED = {PLANNER: {"django_migrations", "auth_user", "planner_event", "planner_changebatch"},
            STATS: {"hits"}}


def checked_copy(source, target):
    if not source.is_file():
        raise CommandError(f"未找到 {source.name}。")
    target.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db, \
            closing(sqlite3.connect(target)) as copy:
        db.backup(copy, pages=256)
        tables = {row[0] for row in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED[target.name] <= tables:
            raise CommandError(f"{target.name} 缺少必要的数据表。")
        # Older snapshots must remain restorable before running migrate.
        if target.name == PLANNER:
            for migration, table, label in [
                ("0006_redeem_code", "planner_redeemcode", "兑换码"),
                ("0007_feedback", "planner_feedback", "反馈"),
            ]:
                if table not in tables and copy.execute(
                    "SELECT 1 FROM django_migrations WHERE app='planner' AND name=?", (migration,)
                ).fetchone():
                    raise CommandError(f"排期库缺少{label}表。")
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise CommandError(f"{target.name} 完整性校验失败。")
        if copy.execute("PRAGMA foreign_key_check").fetchone():
            raise CommandError(f"{target.name} 外键校验失败。")


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def manifest(folder):
    info = json.loads((folder / "verified.json").read_text(encoding="utf-8"))
    if not isinstance(info["files"], dict) or set(info["files"]) not in ({PLANNER}, {PLANNER, STATS}):
        raise CommandError("快照清单无效。")
    if any(not (folder / name).is_file() for name in info["files"]):
        raise CommandError("快照文件缺失。")
    return info


def copy_databases(planner, stats, target):
    if target.exists() or target.is_symlink():
        raise CommandError("目标已存在，请指定新的目录。")
    files = [planner] + ([stats] if stats and stats.exists() else [])
    required = sum(path.stat().st_size for path in files) + 64 * 1024 * 1024
    if shutil.disk_usage(target.parent).free < required:
        raise CommandError("存储空间不足，需额外保留 64 MiB。")
    with TemporaryDirectory(prefix=".partial-", dir=target.parent) as scratch:
        partial = Path(scratch) / "snapshot"
        partial.mkdir(mode=0o700)
        checked_copy(planner, partial / PLANNER)
        if len(files) == 2:
            checked_copy(stats, partial / STATS)
        names = [PLANNER, STATS] if len(files) == 2 else [PLANNER]
        info = {"time": timezone.localtime().isoformat(), "files": {k: digest(partial / k) for k in names}}
        (partial / "verified.json").write_text(json.dumps(info), encoding="utf-8")
        partial.rename(target)
    return target


def stats_backup_enabled():
    try:
        return (settings.DATA / "backup-stats").read_bytes() == b"1"
    except FileNotFoundError:
        return False


def set_stats_backup(enabled):
    # Atomic replacement makes the setting immediately visible to the scheduler.
    with TemporaryDirectory(dir=settings.DATA) as tmp:
        flag = Path(tmp) / "backup-stats"
        flag.write_bytes(b"1" if enabled else b"0")
        flag.replace(settings.DATA / "backup-stats")


def snapshot(now, automatic=False):
    folder = settings.DATA / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    name = now.strftime("auto-%Y%m%d" if automatic else "manual-%Y%m%d-%H%M%S-%f")
    target = folder / name
    if automatic and target.is_dir():
        manifest(target)
        return None
    try:
        stats = settings.STATS_FILE if stats_backup_enabled() else None
    except OSError:
        logging.getLogger("hoyo.backup").warning("stats_setting_unreadable planner_only")
        stats = None
    return copy_databases(settings.DATA / PLANNER, stats, target)


def due_day(now):
    return now.date() if now.hour >= settings.BACKUP_HOUR else now.date() - timedelta(days=1)


def backup_status(now):
    folder = settings.DATA / "backups"
    try:
        if not folder.exists():
            return {"state": "pending"}
        for path in sorted(folder.glob("auto-????????"), reverse=True):
            info = manifest(path)
            created = datetime.fromisoformat(info["time"])
            ready = path.name >= due_day(now).strftime("auto-%Y%m%d")
            return {"state": "ready" if ready else "late", "time": created,
                    "stats": STATS in info["files"]}
        return {"state": "pending"}
    except (OSError, ValueError, KeyError, TypeError, CommandError):
        return {"state": "unknown"}
