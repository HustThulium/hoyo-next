import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from planner.snapshots import snapshot

log = logging.getLogger("hoyo.backup")


class Command(BaseCommand):
    help = "Create a daily verified snapshot after the configured Beijing hour."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Check the schedule once and exit.")

    def handle(self, **options):
        while True:
            now = timezone.localtime()
            try:
                if now.hour >= settings.BACKUP_HOUR:
                    path = snapshot(now, automatic=True)
                    if path:
                        log.info("snapshot_verified name=%s", path.name)
            except Exception as exc:
                if options["once"]:
                    raise
                log.error("snapshot_failed error=%s reason=%s retry_seconds=300", type(exc).__name__, exc)
            if options["once"]:
                return
            time.sleep(300)
