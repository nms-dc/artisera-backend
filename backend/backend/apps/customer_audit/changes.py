import uuid
from collections import OrderedDict

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Min
from .services import _user_or_unknown
from .fields import AUDIT_FIELDS
from .models import CustomerAuditEntry
from .services import _user

Kind = CustomerAuditEntry.Kind
API_TO_ATTR = {api: attr for attr, api in AUDIT_FIELDS.items()}
PAGE_SIZES = (10, 20, 50)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def record_note(customer, note, user=None):
    """An entry with no value change, e.g. a merge:
    record_note(customer, "Merged from INQ-00040", user=request.user)"""
    return CustomerAuditEntry.objects.create(
        customer=customer,
        kind=Kind.NOTE,
        user=user,
        batch=uuid.uuid4(),
        note=note[:255],
    )


def changes_page(customer, *, field=None, user_id=None, page=1, page_size=10):
    """-> (count, results). Raises ValueError for a bad field or userId."""
    attr = None
    if field:
        attr = API_TO_ATTR.get(field)
        if attr is None:
            raise ValueError("Unknown field.")

    all_rows = CustomerAuditEntry.objects.filter(customer=customer).exclude(
        kind=Kind.CREATED
    )

    # Stable entry id: the lowest row id of the whole save, whatever the filters are
    first_id = dict(
        all_rows.exclude(batch=None)
        .values("batch")
        .annotate(m=Min("id"))
        .values_list("batch", "m")
    )

    rows = all_rows
    if attr:
        rows = rows.filter(kind=Kind.CHANGED, field=attr)
    if user_id:
        try:
            rows = rows.filter(user_id=user_id)
            list(rows[:0])  # surfaces an invalid id now
        except (ValueError, DjangoValidationError):
            raise ValueError("Invalid userId.")
    rows = rows.select_related("user__role").order_by("-at", "-id")

    groups = OrderedDict()  # newest first
    for r in rows:
        groups.setdefault(r.batch or f"row-{r.pk}", []).append(r)

    entries = []
    for key, items in groups.items():
        items.sort(key=lambda r: r.id)
        head = items[0]
        entries.append(
            {
                "id": f"aud-{first_id.get(head.batch, head.pk)}",
                "changedAt": _iso(head.at),
                "changedBy": _user_or_unknown(head.user),,
                "note": next((r.note for r in items if r.note), None),
                "changes": [
                    {
                        "field": AUDIT_FIELDS.get(r.field, r.field),
                        "from": r.old_value,
                        "to": r.new_value,
                    }
                    for r in items
                    if r.kind == Kind.CHANGED
                ],
            }
        )

    start = (page - 1) * page_size
    return len(entries), entries[start : start + page_size]
