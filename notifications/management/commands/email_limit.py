"""QA check of the email queue: act as if the daily sending limit were used up, then lift it.

    manage.py email_limit --simulate on    every send waits in the queue, as at the real daily limit
    manage.py email_limit --simulate off   sending is possible again; waiting emails go out, urgent first
    manage.py email_limit                  show the queue (counts only, never addresses)

QA site and development only."""

from collections import Counter

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from notifications.models import NotificationTask
from notifications.queue import paused_until, send_waiting, simulate_limit, simulating_limit


class Command(BaseCommand):
    help = 'Simulate the daily email limit on the QA site, or show the email queue.'

    def add_arguments(self, parser):
        parser.add_argument('--simulate', choices=('on', 'off'))
        parser.add_argument('--send-now', action='store_true', help='Send what is due now (as Celery Beat does).')

    def handle(self, *args, **opts):
        if opts['simulate']:
            if settings.ENVIRONMENT not in ('staging', 'development'):
                raise CommandError('The daily limit can only be simulated on the QA site or a development machine.')
            simulate_limit(opts['simulate'] == 'on')
        if opts['send_now']:
            self.stdout.write(f'Sent now: {send_waiting()}')
        waiting = Counter(NotificationTask.objects.filter(status='queued').values_list('payload__event', flat=True))
        self.stdout.write(f"Simulated limit: {'on' if simulating_limit() else 'off'}; paused until: "
                          f"{paused_until() or 'not paused'}; waiting: {sum(waiting.values())} {dict(waiting)}")
