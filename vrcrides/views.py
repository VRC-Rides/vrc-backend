"""Lightweight operational views (health checks, etc.)."""

from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET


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
    return JsonResponse({"status": "ok", "check": "ready", "database": "up"})
