from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from todos.models import Reminder

NOTIFICATION_TYPE = "REMINDER"
NOTIFICATION_TITLE = "Reminder"
IST = ZoneInfo("Asia/Kolkata")
DEFAULT_TIME = time(0, 0)  # no dueTime = start of day (00:00 IST). CONFIRM the hour.
ON_TIME_WINDOW = timedelta(minutes=5)


def due_key(reminder):
    """Identifies the due moment. A new date or time gives a new key (= a new bell)."""
    t = reminder.due_time
    return f"{reminder.due_date.isoformat()}T{t.strftime('%H:%M') if t else 'day'}"


def due_moment(reminder):
    return datetime.combine(
        reminder.due_date, reminder.due_time or DEFAULT_TIME, tzinfo=IST
    )


def create_bell_notification(reminder, due_at, now):
    from notifications.models import Notification

    # Only the id that matches linkType is set; the others stay null.
    ids = {"inquiry_id": None, "customer_id": None, "sale_id": None, "order_id": None}
    if reminder.link_type and reminder.link_id:
        ids[f"{reminder.link_type}_id"] = reminder.link_id

    values = dict(
        user=reminder.owner,  # the owner gets it, although they created it
        type=NOTIFICATION_TYPE,
        title=NOTIFICATION_TITLE,
        body=reminder.title,
        tab="",  # not nullable; the API returns "" as null
        is_read=False,
        **ids,
    )
    # Fail with a clear message if a field name is wrong, instead of one error per run
    model_fields = {f.name for f in Notification._meta.get_fields()} | {
        f.attname for f in Notification._meta.concrete_fields
    }
    unknown = sorted(set(values) - model_fields)
    if unknown:
        raise RuntimeError(
            f"Notification has no field(s) {unknown}. Its fields: {sorted(model_fields)}"
        )

    notification = Notification.objects.create(**values)
    # createdAt = the reminder's due moment (when it fires on time)
    if now - due_at <= ON_TIME_WINDOW:
        Notification.objects.filter(pk=notification.pk).update(created_at=due_at)
    return notification


class Command(BaseCommand):
    help = "Every minute: bell notification (type REMINDER) for reminders that are due."

    def add_arguments(self, parser):
        parser.add_argument(
            "--mark-existing",
            action="store_true",
            help="Run once before enabling cron: mark reminders already due as notified "
            "without sending anything.",
        )

    def handle(self, *args, **options):
        now = timezone.now()
        today_ist = now.astimezone(IST).date()
        sent = 0
        due = Reminder.objects.filter(
            done=False, due_date__lte=today_ist
        ).select_related("owner")
        for reminder in due:
            key = due_key(reminder)
            due_at = due_moment(reminder)
            if reminder.bell_key == key or due_at > now:
                continue
            if options["mark_existing"]:
                Reminder.objects.filter(pk=reminder.pk).update(bell_key=key)
                continue
            with transaction.atomic():
                # Claim this due moment; only one run can win, so no duplicates.
                # done=False in the filter: a reminder marked done meanwhile is skipped.
                claimed = (
                    Reminder.objects.filter(pk=reminder.pk, done=False)
                    .exclude(bell_key=key)
                    .update(bell_key=key)
                )
                if claimed:
                    create_bell_notification(reminder, due_at, now)
                    sent += 1
        self.stdout.write(f"Reminder notifications: {sent} sent.")
