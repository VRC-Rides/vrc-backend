"""Run the private-file retention job now (PRIVATE_FILE_RETENTION_DAYS; off when 0)."""

from django.core.management.base import BaseCommand

from vrcrides.retention import purge_expired_private_files


class Command(BaseCommand):
    help = 'Delete trip/claim photos and insurance proofs older than PRIVATE_FILE_RETENTION_DAYS.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, dry_run=False, **options):
        result = purge_expired_private_files(dry_run=dry_run)
        if not result['enabled']:
            self.stdout.write('Retention is off (PRIVATE_FILE_RETENTION_DAYS=0). Nothing deleted.')
        elif dry_run:
            self.stdout.write(f"Would delete {result['would_delete']} files older than {result['days']} days.")
        else:
            self.stdout.write(f"Deleted {result['deleted']} files older than {result['days']} days.")
