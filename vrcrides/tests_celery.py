from django.conf import settings
from django.test import SimpleTestCase

from vrcrides.celery import app


class BeatScheduleTests(SimpleTestCase):
    def test_every_scheduled_task_is_registered(self):
        # Same discovery the worker does at start-up (autodiscover_tasks runs on this signal).
        app.loader.import_default_modules()
        scheduled = sorted({entry['task'] for entry in settings.CELERY_BEAT_SCHEDULE.values()})
        self.assertTrue(scheduled)
        missing = [name for name in scheduled if name not in app.tasks]
        self.assertEqual(missing, [], 'Beat schedules tasks that no worker would run')
