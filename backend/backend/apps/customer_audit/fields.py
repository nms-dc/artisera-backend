from django.contrib.auth import get_user_model
from django.utils import timezone

# model field -> API field name. Order = order shown in the Audit Trail tab.
AUDIT_FIELDS = {
    "name": "name",
    "code": "code",
    "phone": "phone",
    "alt_phone": "altPhone",
    "email": "email",
    "location": "location",
    "state": "state",
    "address1": "address1",
    "address2": "address2",
    "pin": "pin",
    "country": "country",
    "customer_since": "customerSince",
    "status": "status",
    "source": "source",
    "rm": "rm",
    "notes": "notes",
    "ltv": "ltv",
}


def raw(customer, attr):
    return customer.rm_id if attr == "rm" else getattr(customer, attr)


def display(attr, value):
    """Display string, or None for empty (rm = user name, dates = YYYY-MM-DD)."""
    if value in (None, ""):
        return None
    if attr == "rm":
        user = get_user_model().objects.filter(pk=value).first()
        return (getattr(user, "name", None) or str(user)) if user else None
    if attr == "customer_since":
        return (
            timezone.localtime(value).date().isoformat()
            if hasattr(value, "hour")
            else str(value)
        )
    return str(value)
