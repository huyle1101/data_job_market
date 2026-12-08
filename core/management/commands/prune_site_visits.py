from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.analytics import RANGE_CHOICES
from core.models import SiteVisit

# The stats page compares its longest range with the range before it,
# so it reads back twice that far.
MIN_DAYS = 2 * max(RANGE_CHOICES)
BATCH_SIZE = 10_000


class Command(BaseCommand):
    help = "Delete SiteVisit rows older than --days (default and minimum: what the stats page reads)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=MIN_DAYS)
        parser.add_argument("--dry-run", action="store_true", help="Count the rows, delete nothing.")

    def handle(self, *args, days, dry_run, **options):
        if days < MIN_DAYS:
            raise CommandError(
                f"--days must be at least {MIN_DAYS}: the stats page compares the last "
                f"{max(RANGE_CHOICES)} days with the {max(RANGE_CHOICES)} days before."
            )

        cutoff = timezone.now() - timedelta(days=days)
        old = SiteVisit.objects.filter(created_at__lt=cutoff)

        if dry_run:
            self.stdout.write(f"{old.count()} visits older than {days} days (before {cutoff:%Y-%m-%d}).")
            return

        # Small batches keep each DELETE short, so page views are not blocked.
        deleted = 0
        while True:
            ids = list(old.values_list("id", flat=True)[:BATCH_SIZE])
            if not ids:
                break
            deleted += SiteVisit.objects.filter(id__in=ids).delete()[0]

        self.stdout.write(self.style.SUCCESS(
            f"Deleted {deleted} visits older than {days} days (before {cutoff:%Y-%m-%d})."
        ))
