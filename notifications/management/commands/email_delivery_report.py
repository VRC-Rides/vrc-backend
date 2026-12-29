"""What SES reported for real emails: python manage.py email_delivery_report --subject "[QA3" [--wait 600]

Counts by status (delivered, delayed, bounced, ...) and lists every email that is not delivered, by subject only
(never the address). With --wait it checks again every 15 seconds until every email has a final answer or the time
runs out. "Sent" is never the same as "delivered".
"""

import time

from django.core.management.base import BaseCommand

from notifications.models import EmailDelivery

FINAL = {'delivered', 'bounced', 'complained', 'rejected', 'failed'}


def report(subject: str, since_minutes: int):
    from datetime import timedelta

    from django.utils import timezone

    rows = EmailDelivery.objects.filter(created_at__gte=timezone.now() - timedelta(minutes=since_minutes))
    if subject:
        rows = rows.filter(subject__startswith=subject)
    return list(rows.order_by('subject', '-created_at'))


class Command(BaseCommand):
    help = 'Delivery status of real emails, from SES events.'

    def add_arguments(self, parser):
        parser.add_argument('--subject', default='', help='Only subjects starting with this, e.g. "[QA3".')
        parser.add_argument('--since-minutes', type=int, default=24 * 60)
        parser.add_argument('--wait', type=int, default=0, help='Seconds to wait for final answers.')

    def handle(self, *args, subject, since_minutes, wait, **opts):
        deadline = time.monotonic() + max(0, wait)
        while True:
            rows = report(subject, since_minutes)
            if all(r.status in FINAL for r in rows) or time.monotonic() >= deadline:
                break
            time.sleep(15)
        counts = {}
        for r in rows:
            counts[r.status] = counts.get(r.status, 0) + 1
        self.stdout.write(f'{len(rows)} emails: ' + ', '.join(f'{v} {k}' for k, v in sorted(counts.items())))
        for r in rows:
            if r.status != 'delivered':
                self.stdout.write(f'  {r.status}: {r.subject}')
        delivered = counts.get('delivered', 0)
        self.stdout.write(f'Delivered: {delivered} of {len(rows)}')
