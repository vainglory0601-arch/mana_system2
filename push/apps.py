from django.apps import AppConfig


class PushConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "push"
    verbose_name = "Phone notifications"

    def ready(self):
        from . import signals
        signals.connect()
