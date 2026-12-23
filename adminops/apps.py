from django.apps import AppConfig


class AdminopsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'adminops'

    def ready(self):
        from . import scheduler  # noqa: F401 - connects the Celery Beat heartbeat signal
