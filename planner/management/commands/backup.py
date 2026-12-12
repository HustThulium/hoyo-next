import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone


class Command(BaseCommand):
    help = "Create and verify a private SQLite snapshot in the data directory."

    def handle(self, **options):
        dest = Path(settings.DATA) / "backups"
        dest.mkdir(mode=0o700, exist_ok=True)
        target = dest / timezone.localtime().strftime("hoyo-%Y%m%d-%H%M%S-%f.sqlite3")
        target.touch(mode=0o600, exist_ok=False)
        connection.ensure_connection()
        db = sqlite3.connect(target)
        try:
            connection.connection.backup(db)
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise CommandError("备份完整性校验失败。")
        finally:
            db.close()
        self.stdout.write(str(target))
