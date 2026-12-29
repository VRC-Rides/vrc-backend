"""Send (or write to files) one sample of every email, numbered "[QA 01/NN] ...", to a QA address.

QA site and development only; the address must be on the QA_EMAIL_ALLOW list. Sample data is made up."""

import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from notifications.samples import build_samples, send_sample


class Command(BaseCommand):
    help = 'Send a numbered sample of every email to an allowed QA address.'

    def add_arguments(self, parser):
        who = parser.add_mutually_exclusive_group(required=True)
        who.add_argument('--to', help='Recipient; must be in QA_EMAIL_ALLOW.')
        who.add_argument('--to-allowed', type=int, metavar='N',
                         help='Send to address number N of QA_EMAIL_ALLOW, so no address shows in a public log.')
        parser.add_argument('--only', type=int, help='Send only sample number N.')
        parser.add_argument('--dry-run', action='store_true', help='Render and list; send nothing.')
        parser.add_argument('--pause', type=float, default=4.0,
                            help='Seconds to wait between emails, so they go out slowly (default 4).')
        parser.add_argument('--out', help='Folder to write each email as HTML (and text) for preview.')
        parser.add_argument('--image-url', help='Car photo to show in the samples (default: a QA car in this database).')

    def handle(self, *args, **opts):
        if settings.ENVIRONMENT not in ('staging', 'development'):
            raise CommandError('Sample emails can only be sent from the QA site or a development machine.')
        to = (opts['to'] or '').strip().lower()
        if opts.get('to_allowed'):
            n = opts['to_allowed']
            if not 1 <= n <= len(settings.QA_EMAIL_ALLOW):
                raise CommandError(f'There is no address #{n} on the QA email allow list.')
            to = settings.QA_EMAIL_ALLOW[n - 1]
            self.stdout.write(f"Sending to address #{n} ({to.rsplit('@', 1)[-1]})")
        if not opts['dry_run'] and to not in settings.QA_EMAIL_ALLOW:
            raise CommandError(f'{to} is not on the QA email allow list (QA_EMAIL_ALLOW).')
        samples = build_samples(opts.get('image_url'))
        if opts['only'] is not None:
            samples = [s for s in samples if s['number'] == opts['only']]
            if not samples:
                raise CommandError(f"There is no sample number {opts['only']}.")
        out_dir = Path(opts['out']) if opts.get('out') else None
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
        sent = 0
        for s in samples:
            if out_dir:
                stem = f"{s['number']:02d}-{s['event']}"
                (out_dir / f'{stem}.html').write_text(s['html'], encoding='utf-8')
                (out_dir / f'{stem}.txt').write_text(f"{s['subject']}\n\n{s['text']}", encoding='utf-8')
            if not opts['dry_run']:
                if sent and opts['pause'] > 0:
                    time.sleep(opts['pause'])
                send_sample(s, to)
                sent += 1
            self.stdout.write(f"{s['subject']}  ({s['audience']}, {s['status']})")
        self.stdout.write(f"{sent} sent, {len(samples)} rendered.")
