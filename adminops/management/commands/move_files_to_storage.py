"""Copy files from local disk to the configured S3 buckets (STORAGE_BACKEND=s3).

Car and sale photos go from MEDIA_ROOT to the public bucket; private documents and
trip photos go from PRIVATE_MEDIA_ROOT to the private, encrypted bucket. Same names,
so database rows need no change. Safe to re-run (files already there are skipped);
local files are never deleted: remove them yourself after checking the copy.

    python manage.py move_files_to_storage --dry-run
    python manage.py move_files_to_storage
"""

import os

from django.conf import settings
from django.core.files import File
from django.core.files.storage import storages
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from vrcrides.storage import ALLOWED_PHOTO_TYPES, PUBLIC_PHOTO_MAX_SIDE, clean_photo, sniff_type


def _walk(root):
    if not os.path.isdir(root):
        return
    for folder, _dirs, files in os.walk(root):
        for filename in files:
            full = os.path.join(folder, filename)
            yield full, os.path.relpath(full, root).replace(os.sep, '/')


class Command(BaseCommand):
    help = 'Copy local media and private files to the S3 buckets set by STORAGE_BACKEND=s3.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List what would be copied; copy nothing.')

    def handle(self, *args, dry_run=False, **options):
        if settings.STORAGE_BACKEND != 's3':
            raise CommandError('Set STORAGE_BACKEND=s3 (and the S3_* settings) before moving files.')
        plan = [(str(settings.MEDIA_ROOT), storages['default'], 'public'),
                (str(settings.PRIVATE_MEDIA_ROOT), storages['private'], 'private')]
        copied = present = failed = 0
        for root, target, label in plan:
            for full, name in _walk(root):
                if target.exists(name):
                    present += 1
                    continue
                if dry_run:
                    self.stdout.write(f'Would copy {label}: {name}')
                    copied += 1
                    continue
                try:
                    with open(full, 'rb') as handle:
                        content = File(handle, name=os.path.basename(name))
                        if label == 'public' and sniff_type(handle) in ALLOWED_PHOTO_TYPES:
                            # Photos stored before photo cleaning may carry GPS metadata: strip it on the way.
                            try:
                                content = clean_photo(handle, max_side=PUBLIC_PHOTO_MAX_SIDE)
                            except ValidationError:  # unreadable: copy as it is and say so
                                self.stderr.write(f'Copied without cleaning (not a readable photo): {name}')
                                handle.seek(0)
                        saved = target.save(name, content)
                    if saved != name:  # never happens with file_overwrite=False on a missing key
                        raise CommandError(f'Stored under a different name: {saved}')
                    copied += 1
                except Exception as exc:  # noqa: BLE001 - report and continue
                    failed += 1
                    self.stderr.write(f'Failed {label}: {name}: {exc.__class__.__name__}')
        verb = 'Would copy' if dry_run else 'Copied'
        self.stdout.write(f'{verb} {copied} files; already there {present}; failed {failed}.')
        if failed:
            raise CommandError(f'{failed} files failed; re-run to retry.')
