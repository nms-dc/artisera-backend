"""
CRON JOB SHELL SCRIPT:
0 9 * * * cd /path/to/project && docker compose exec -T backend python manage.py send_certificate_due_notifications >> /var/log/cert_due.log 2>&1



# 1. To list what would go out today, sends nothing
docker compose exec backend python manage.py send_certificate_due_notifications --dry-run

# 2. test with a known due date, e.g. SAL-00011 is snoozed to 2026-12-14
docker compose exec backend python manage.py send_certificate_due_notifications --date 2026-12-14

# 3. run the same command again: it must say "notified 0, skipped 1"
"""

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from gallery.models import CertificateDueNotice, Order
from gallery.services import (
    CERTIFICATE_DUE_BASE_Q,
    certificate_due_date_for,
    certificate_due_filter,
)

logger = logging.getLogger(__name__)

NOTIFICATION_TYPE = "CERTIFICATE_DUE"  # must be exactly this value
RECIPIENT_ROLE_NAMES = ("Admin", "Gallery Manager")


# ---------------------------------------------------------------------------
# ADAPTERS: the only 3 places that depend on parts of your project I can't see.
# ---------------------------------------------------------------------------
def get_recipients():
    """Active Admin and Gallery Manager users.
    ADJUST the role lookup to how roles are stored in your User model."""
    User = get_user_model()
    return list(
        User.objects.filter(
            is_active=True, role__name__in=RECIPIENT_ROLE_NAMES
        ).distinct()
    )


def create_in_app_notification(user, order, title, body):
    """ADJUST field names to your notifications.Notification model.
    Required values: type, title, body, orderId, read=False; inquiryId, customerId,
    saleId and tab stay null."""
    from notifications.models import Notification

    return Notification.objects.create(
        user=user,
        type=NOTIFICATION_TYPE,
        title=title,
        body=body,
        order=order,
        read=False,
    )


def send_email_to(recipients, subject, body):
    """Replace with your email service call if you have one (see Email section)."""
    emails = [u.email for u in recipients if getattr(u, "email", None)]
    if not emails:
        return
    send_mail(
        subject,
        body,
        getattr(settings, "DEFAULT_FROM_EMAIL", None),
        emails,
        fail_silently=False,
    )


# ---------------------------------------------------------------------------
class Command(BaseCommand):
    help = "Daily: notify Gallery Manager and Admin about certificates due today."

    def add_arguments(self, parser):
        parser.add_argument(
            "--date", help="Run as if today were YYYY-MM-DD (for testing)."
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="List only, send nothing."
        )

    def handle(self, *args, **options):
        today = (
            parse_date(options["date"]) if options.get("date") else timezone.localdate()
        )
        if today is None:
            self.stderr.write("Invalid --date, use YYYY-MM-DD.")
            return
        dry = options["dry_run"]

        orders = (
            Order.objects.filter(CERTIFICATE_DUE_BASE_Q)
            .filter(certificate_due_filter("today"))
            .select_related("sale")
        )
        recipients = get_recipients()
        sent = skipped = 0

        for order in orders:
            # Same rule as the Certificates list: separate plan, dispatched,
            # not yet sent, due date (snoozed date if snoozed) is today.
            due = certificate_due_date_for(order)
            if due != today:
                continue
            if dry:
                self.stdout.write(f"[dry-run] {order.order_number} due {due}")
                continue

            title = "Certificate due today"
            body = f"Certificate for order {order.order_number} is due today."

            with transaction.atomic():
                _, created = CertificateDueNotice.objects.get_or_create(
                    order=order, due_date=due
                )
                if not created:  # already notified for this due date
                    skipped += 1
                    continue
                for user in recipients:
                    create_in_app_notification(user, order, title, body)

            # Email after the DB work is committed; a mail failure must not undo it
            try:
                send_email_to(recipients, f"{title}: {order.order_number}", body)
            except Exception:
                logger.exception(
                    "Certificate due email failed for %s", order.order_number
                )
            sent += 1

        self.stdout.write(
            f"Certificate due job {today}: notified {sent}, skipped {skipped}."
        )
