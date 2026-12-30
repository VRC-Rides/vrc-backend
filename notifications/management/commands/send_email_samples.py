"""Send (or write to files) one sample of every email, numbered "[QA 01/NN] ...", to a QA address.

QA site and development only; the address must be on the QA_EMAIL_ALLOW list. Samples are filled from QA test
records (notifications.samples). Before anything is sent, every photo and link in every sample is opened over HTTP;
one that does not open stops the run (--no-check skips this, for tests and offline previews)."""

import re
import time
import urllib.request
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from notifications.samples import build_samples, send_sample


class Command(BaseCommand):
    help = 'Send a numbered sample of every email to an allowed QA address.'

    def add_arguments(self, parser):
        who = parser.add_mutually_exclusive_group(required=False)
        who.add_argument('--to', help='Recipient; must be in QA_EMAIL_ALLOW.')
        who.add_argument('--to-allowed', type=int, metavar='N',
                         help='Send to address number N of QA_EMAIL_ALLOW, so no address shows in a public log.')
        parser.add_argument('--only', type=int, help='Send only sample number N.')
        parser.add_argument('--dry-run', action='store_true', help='Render and list; send nothing.')
        parser.add_argument('--pause', type=float, default=4.0,
                            help='Seconds to wait between emails, so they go out slowly (default 4).')
        parser.add_argument('--wait', type=int, default=0,
                            help='After sending, wait up to this many seconds for SES to report each delivery.')
        parser.add_argument('--out', help='Folder to write each email as HTML (and text) for preview.')
        parser.add_argument('--prefix', default='QA2', help='Subject prefix, e.g. QA2 gives "[QA2 01/NN] ...".')
        parser.add_argument('--no-check', action='store_true', help='Do not open the photos and links first.')
        parser.add_argument('--keep-going', type=float, default=0, metavar='HOURS',
                            help='Wait for room in the daily limit and keep sending for up to this many hours; '
                                 'samples already handed to SES are not sent again.')
        parser.add_argument('--mailbox', action='store_true',
                            help='Send to the QA test mailbox (an example.com address), not to a real inbox.')

    def _wait_for_room(self, deadline: float) -> bool:
        """Samples use only what is left of the daily limit, after real emails (notifications.queue)."""
        from notifications.queue import room_for_samples

        while room_for_samples() <= 0:
            if time.time() + 900 > deadline:
                return False
            self.stdout.write(f"{time.strftime('%H:%M:%S')} waiting: real emails first, or no room in the limit")
            time.sleep(900)
        return True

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
        if opts.get('mailbox'):
            to = 'samples@example.com'  # never on the allow list: the routing backend keeps it in the test mailbox
        elif not to and not opts['dry_run']:
            raise CommandError('Give --to, --to-allowed N or --mailbox.')
        elif not opts['dry_run'] and to not in settings.QA_EMAIL_ALLOW:
            raise CommandError(f'{to} is not on the QA email allow list (QA_EMAIL_ALLOW).')
        samples = build_samples(opts['prefix'])
        if opts['only'] is not None:
            samples = [s for s in samples if s['number'] == opts['only']]
            if not samples:
                raise CommandError(f"There is no sample number {opts['only']}.")
        if not opts['no_check']:
            broken = check_samples(samples)
            if broken:
                for line in broken:
                    self.stderr.write(line)
                raise CommandError(f'{len(broken)} photo(s) or link(s) do not open; nothing was sent.')
            self.stdout.write('Every photo and link opened.')
        out_dir = Path(opts['out']) if opts.get('out') else None
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
        sent = 0
        deadline = time.time() + opts['keep_going'] * 3600
        for s in samples:
            if out_dir:
                stem = f"{s['number']:02d}-{s['event']}"
                (out_dir / f'{stem}.html').write_text(s['html'], encoding='utf-8')
                (out_dir / f'{stem}.txt').write_text(f"{s['subject']}\n\n{s['text']}", encoding='utf-8')
            if not opts['dry_run']:
                if opts['keep_going'] and already_sent(s['subject']):
                    continue
                if not opts.get('mailbox') and not self._wait_for_room(deadline):
                    self.stdout.write('Stopped: no room left in the daily limit for samples.')
                    break
                if sent and opts['pause'] > 0:
                    time.sleep(opts['pause'])
                try:
                    send_sample(s, to)
                except Exception as exc:  # noqa: BLE001
                    from notifications.queue import classify, pause

                    kind = classify(exc)
                    if not opts['keep_going'] or kind == 'permanent':
                        raise
                    if kind == 'limit':
                        pause()  # the real daily limit: real emails wait too, and go first afterwards
                    self.stdout.write(f"{time.strftime('%H:%M:%S')} waiting ({kind})")
                    sent_now = False
                    while not sent_now:
                        time.sleep(900 if kind == 'limit' else 120)
                        if not self._wait_for_room(deadline):
                            break
                        try:
                            send_sample(s, to)
                            sent_now = True
                        except Exception as again:  # noqa: BLE001
                            kind = classify(again)
                            if kind == 'permanent' or time.time() > deadline:
                                raise
                            self.stdout.write(f"{time.strftime('%H:%M:%S')} waiting ({kind})")
                    if not sent_now:
                        break
                sent += 1
            self.stdout.write(f"{time.strftime('%H:%M:%S')} {s['subject']}  ({s['audience']}, {s['status']})")
        self.stdout.write(f"{sent} handed to SES or the test mailbox, {len(samples)} rendered.")
        if sent and opts.get('wait') and not opts.get('mailbox'):
            from django.core.management import call_command

            call_command('email_delivery_report', subject=f"[{opts['prefix']} ", since_minutes=180,
                         wait=opts['wait'], stdout=self.stdout)


def already_sent(subject: str) -> bool:
    from notifications.models import EmailDelivery

    return EmailDelivery.objects.filter(subject=subject[:300]).exclude(status=EmailDelivery.Status.FAILED).exists()


_SRC = re.compile(r'<img[^>]+src="([^"]+)"')
_HREF = re.compile(r'<a[^>]+href="([^"]+)"')


def _opens(url: str, image: bool) -> str:
    """'' when the address answers 200 (an image must be JPEG or PNG), else what went wrong."""
    try:
        request = urllib.request.Request(url.replace('&amp;', '&'), headers={'User-Agent': 'VRC Rides sample check'})
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - our own QA addresses
            kind = response.headers.get('Content-Type', '')
            if response.status != 200:
                return f'HTTP {response.status}'
            if image and kind.split(';')[0] not in ('image/jpeg', 'image/png'):
                return f'not a JPEG or PNG ({kind})'
            return ''
    except Exception as exc:  # noqa: BLE001
        return str(exc)[:120]


def check_samples(samples) -> list[str]:
    """Open every photo and link once; returns a line per one that does not open."""
    seen, broken = {}, []
    for s in samples:
        for image, pattern in ((True, _SRC), (False, _HREF)):
            for url in pattern.findall(s['html']):
                if url.startswith('mailto:'):
                    continue
                if url not in seen:
                    seen[url] = _opens(url, image)
                if seen[url]:
                    broken.append(f"{s['number']:02d} {s['event']}: {url.split('?')[0]} -> {seen[url]}")
    return broken
