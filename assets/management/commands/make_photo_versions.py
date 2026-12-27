"""Make the smaller WebP copies (480, 960 and 1600 px wide) of every public car and sale photo
that does not have them yet. Safe to run again; originals are never changed.

    python manage.py make_photo_versions            # all photos
    python manage.py make_photo_versions --dry-run  # count only
"""

from django.core.management.base import BaseCommand

from assets.models import VehicleImage
from marketplace.models import SaleListingImage
from vrcrides.imaging import build_versions


class Command(BaseCommand):
    help = 'Create smaller copies of existing car and sale photos.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Only count what would be made.')

    def handle(self, *args, **options):
        done = skipped = 0
        for model in (VehicleImage, SaleListingImage):
            for image in model.objects.all().iterator():
                # build_versions makes every width smaller than the original in one go, so a row with
                # any copies recorded is done (a 1200 px photo has 480 and 960 only). Rows with none,
                # such as photos narrower than 480 px, are checked again; that is cheap.
                if image.versions:
                    skipped += 1
                    continue
                if options['dry_run']:
                    done += 1
                    continue
                versions = build_versions(image.image)
                if versions != image.versions:
                    image.versions = versions
                    image.save(update_fields=['versions'])
                done += 1
        self.stdout.write(f'{"Would make" if options["dry_run"] else "Made"} copies for {done} photos; {skipped} already done.')
