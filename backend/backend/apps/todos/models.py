from django.conf import settings
from django.db import models


class Reminder(models.Model):
    PRIORITIES = ("High", "Normal", "Low")
    LINK_TYPES = ("inquiry", "sale", "order")

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reminders"
    )
    title = models.CharField(max_length=200)
    due_date = models.DateField()
    due_time = models.TimeField(null=True, blank=True)
    priority = models.CharField(max_length=10, default="Normal")
    note = models.TextField(blank=True, default="")
    link_type = models.CharField(max_length=10, blank=True, default="")
    link_id = models.UUIDField(null=True, blank=True)
    done = models.BooleanField(default=False)
    done_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    bell_key = models.CharField(
        max_length=20, blank=True, default=""
    )  # due moment already notified

    class Meta:
        ordering = ["due_date", "due_time", "id"]
        indexes = [models.Index(fields=["owner", "done"])]
