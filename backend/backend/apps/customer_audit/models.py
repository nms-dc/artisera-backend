from django.conf import settings
from django.db import models


class CustomerAuditEntry(models.Model):
    class Kind(models.TextChoices):
        CREATED = "created"
        CHANGED = "changed"

    customer = models.ForeignKey(
        "inquiries.Customer", on_delete=models.CASCADE, related_name="audit_entries"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    field = models.CharField(max_length=40, blank=True, default="")  # model field name
    old_value = models.TextField(null=True, blank=True)  # display string
    new_value = models.TextField(null=True, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["customer", "at"])]
