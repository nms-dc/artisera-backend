from collections import defaultdict

from django.db.models import Sum

from inquiries.models import Inquiry, Sale
from inquiries.serializers import derive_customer_type
from .fields import AUDIT_FIELDS, display, raw


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None  # stored in UTC


def _user(u):
    if u is None:
        return None
    role = getattr(u, "role", None)
    return {
        "id": str(u.id),
        "name": getattr(u, "name", None) or str(u),
        "email": u.email,
        "role": getattr(role, "name", None),
    }


UNKNOWN_USER = {"id": "", "name": "Unknown user", "email": "", "role": ""}


def _user_or_unknown(u):
    """Never null: a real user object, or the Unknown user object."""
    return _user(u) or dict(UNKNOWN_USER)


def build_history(customer):
    entries = list(
        customer.audit_entries.select_related("user__role").order_by("at", "id")
    )

    created = next((e for e in entries if e.kind == "created"), None)
    users, changes = {}, defaultdict(list)
    if created and created.user:
        users[created.user_id] = created.user
    for e in entries:
        if e.kind == "changed":
            changes[e.field].append(e)
            if e.user:
                users[e.user_id] = e.user

    fields = []
    for attr, api_name in AUDIT_FIELDS.items():
        current = display(attr, raw(customer, attr))
        rows = changes.get(attr, [])
        if rows:
            original = rows[0].old_value  # value before the first change
            trail = [r.new_value for r in rows]  # oldest first, original excluded
            if trail[-1] != current:  # a change made outside the app
                trail.append(current)
        else:
            original, trail = current, []
        fields.append(
            {
                "field": api_name,
                "original": original,
                "current": trail[-1] if trail else original,
                "trail": trail,
            }
        )

    # Calculated fields (not stored, so no trail)
    inquiries = Inquiry.objects.filter(customer=customer)
    ctype = derive_customer_type(
        inquiries.count(), inquiries.filter(status="Won").count()
    )
    ltv = (
        Sale.objects.filter(
            inquiry__customer=customer, inquiry__status="Won"
        ).aggregate(total=Sum("total_value"))["total"]
        or 0
    )
    for name, value in (("customerType", ctype), ("ltv", f"{ltv:.2f}")):
        fields.append({"field": name, "original": value, "current": value, "trail": []})

    return {
        "original": {
            "createdAt": _iso(customer.created_at),
            "createdBy": _user_or_unknown(created.user if created else None),
        },
        "fields": fields,
        "users": sorted((_user(u) for u in users.values()), key=lambda u: u["name"]),
    }
