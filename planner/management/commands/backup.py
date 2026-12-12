from django.core.management.base import BaseCommand
from django.utils import timezone

from planner.snapshots import snapshot


class Command(BaseCommand):
    help = "Create and verify a private snapshot of the planner and available statistics."

    def handle(self, **options):
        self.stdout.write(str(snapshot(timezone.localtime())))
