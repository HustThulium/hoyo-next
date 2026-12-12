from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from planner.snapshots import PLANNER, STATS, copy_databases, digest, manifest


class Command(BaseCommand):
    help = "Restore a verified snapshot to a new directory without touching active data."

    def add_arguments(self, parser):
        parser.add_argument("source", type=Path)
        parser.add_argument("destination", type=Path)

    def handle(self, source, destination, **options):
        if source.is_file():  # Pre-v0.5.0 single-file planner snapshot.
            planner, stats = source, None
        elif (source / "verified.json").is_file():
            try:
                files = manifest(source)["files"]
                if any(digest(source / name) != checksum for name, checksum in files.items()):
                    raise CommandError("快照 SHA-256 校验失败。")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise CommandError("无法读取快照清单。") from exc
            planner, stats = source / PLANNER, source / STATS if STATS in files else None
        else:
            raise CommandError("请提供已校验的快照目录或旧版排期快照文件。")
        if not destination.parent.is_dir():
            raise CommandError("目标目录的父目录不存在。")
        result = copy_databases(planner, stats, destination)
        self.stdout.write(str(result))
