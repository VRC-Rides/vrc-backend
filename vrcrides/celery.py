import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vrcrides.settings")

app = Celery("vrcrides")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
