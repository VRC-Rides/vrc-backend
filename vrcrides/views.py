"""Lightweight operational views (health checks, etc.)."""

from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from adminops.scheduler import check_scheduled_jobs, check_scheduled_jobs_throttled


@require_GET
def health_live(request):
    """
    Liveness probe — process is up. Use behind a load balancer.
    Does not check DB (use health_ready for that).
    """
    return JsonResponse({"status": "ok", "check": "live"})


@require_GET
def health_ready(request):
    """
    Readiness probe — app can serve traffic (DB reachable).
    """
    try:
        connection.ensure_connection()
    except Exception:
        return JsonResponse({"status": "unavailable", "check": "ready", "database": "down"}, status=503)
    # The load balancer polls this endpoint, so it doubles as the Celery Beat watchdog
    # (throttled; never changes the readiness answer).
    check_scheduled_jobs_throttled()
    return JsonResponse({"status": "ok", "check": "ready", "database": "up"})


@require_GET
def health_jobs(request):
    """Scheduled jobs (Celery Beat) are running: 503 if any is overdue. For an uptime monitor."""
    stale = check_scheduled_jobs()
    status = 503 if stale else 200
    return JsonResponse({"status": "stale" if stale else "ok", "check": "jobs", "stale": stale}, status=status)


def robots_txt(request):
    """The API is never meant for search engines (production or not)."""
    from django.http import HttpResponse

    return HttpResponse('User-agent: *\nDisallow: /\n', content_type='text/plain')
