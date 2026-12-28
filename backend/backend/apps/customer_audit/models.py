import uuid

from django.conf import settings
from django.db import models


class CustomerAuditEntry(models.Model):
    """One row per changed field. Rows saved together share one `batch` (= one entry
    in the changes list). A row with kind 'note' is an entry with no value change."""

    class Kind(models.TextChoices):
        CREATED = "created"
        CHANGED = "changed"
        NOTE = "note"

    customer = models.ForeignKey(
        "inquiries.Customer", on_delete=models.CASCADE, related_name="audit_entries"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    field = models.CharField(max_length=40, blank=True, default="")  # model field name
    old_value = models.TextField(null=True, blank=True)  # display string
    new_value = models.TextField(null=True, blank=True)
    batch = models.UUIDField(
        null=True, blank=True, db_index=True
    )  # one save = one batch
    note = models.CharField(
        max_length=255, blank=True, default=""
    )  # e.g. "Merged from INQ-00040"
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
        indexes = [models.Index(fields=["customer", "at"])]  # customer + changedAt
