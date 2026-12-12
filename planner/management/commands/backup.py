from django.core.management.base import BaseCommand
from django.utils import timezone

from planner.snapshots import snapshot


class Command(BaseCommand):
    help = "Back up the planner and, if enabled, available statistics."

    def handle(self, **options):
        self.stdout.write(str(snapshot(timezone.localtime())))
