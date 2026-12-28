from django.apps import AppConfig


class CustomerAuditConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "customer_audit"

    def ready(self):
        from . import signals  # noqa: F401
