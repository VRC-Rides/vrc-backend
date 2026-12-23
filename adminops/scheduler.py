"""
Celery Beat watchdog.

Every job in CELERY_BEAT_SCHEDULE records a heartbeat when it finishes
successfully (task_postrun signal, in the worker). The check runs in the API
process, not in Celery, so it still fires when Beat or the workers are down: it is
called by the readiness probe (throttled) and by GET /health/jobs/ (for an uptime
monitor). Admins get one alert per outage.
"""

import logging
import time
from datetime import timedelta

from celery.signals import task_postrun
from django.conf import settings
from django.utils import timezone

from notifications.services import alert_admins

logger = logging.getLogger(__name__)

MIN_STALE = timedelta(minutes=15)
REALERT_AFTER = timedelta(hours=6)
CHECK_EVERY_SECONDS = 300
_last_check = 0.0


def scheduled_jobs() -> dict[str, float]:
    """Task name -> interval in seconds."""
    jobs = {}
    for entry in settings.CELERY_BEAT_SCHEDULE.values():
        schedule = entry['schedule']
        seconds = schedule.total_seconds() if hasattr(schedule, 'total_seconds') else float(schedule)
        jobs[entry['task']] = min(seconds, jobs.get(entry['task'], seconds))
    return jobs


def _stale_after(interval_seconds: float) -> timedelta:
    return max(timedelta(seconds=3 * interval_seconds), MIN_STALE)


@task_postrun.connect
def record_job_run(sender=None, task=None, state=None, **kwargs):
    name = getattr(task, 'name', None) or getattr(sender, 'name', None)
    if state != 'SUCCESS' or name not in scheduled_jobs():
        return
    from .models import ScheduledJobRun

    try:
        ScheduledJobRun.objects.update_or_create(name=name, defaults={'last_run_at': timezone.now(), 'alerted_at': None})
    except Exception:  # noqa: BLE001 - a heartbeat must never break the job
        logger.exception('Could not record heartbeat for %s', name)


def check_scheduled_jobs() -> list[str]:
    """Names of scheduled jobs that have not finished in time; alerts admins once."""
    from .models import ScheduledJobRun

    now = timezone.now()
    stale = []
    for name, interval in sorted(scheduled_jobs().items()):
        run, _ = ScheduledJobRun.objects.get_or_create(name=name)
        if now - (run.last_run_at or run.created_at) > _stale_after(interval):
            stale.append(run)
    to_alert = [r for r in stale if not r.alerted_at or now - r.alerted_at > REALERT_AFTER]
    if to_alert:
        lines = [f'- {r.name}: last finished {r.last_run_at:%Y-%m-%d %H:%M} UTC' if r.last_run_at
                 else f'- {r.name}: has not run since {r.created_at:%Y-%m-%d %H:%M} UTC' for r in to_alert]
        alert_admins(
            subject='Scheduled jobs stopped running',
            body='These Celery Beat jobs are overdue (expiries, payouts, refunds and deposits depend on them):\n'
                 + '\n'.join(lines) + '\nCheck that exactly one beat process and the workers are running.',
            metadata={'jobs': [r.name for r in to_alert]},
        )
        ScheduledJobRun.objects.filter(pk__in=[r.pk for r in to_alert]).update(alerted_at=now)
    return [r.name for r in stale]


def check_scheduled_jobs_throttled() -> None:
    """At most one check per CHECK_EVERY_SECONDS per process; never raises."""
    global _last_check
    if time.monotonic() - _last_check < CHECK_EVERY_SECONDS:
        return
    _last_check = time.monotonic()
    try:
        check_scheduled_jobs()
    except Exception:  # noqa: BLE001 - a health probe must not fail because of the watchdog
        logger.exception('Scheduled job check failed')
