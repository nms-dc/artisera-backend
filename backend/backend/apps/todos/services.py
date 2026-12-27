from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from gallery.models import Order
from gallery.services import (
    CERTIFICATE_DUE_BASE_Q,
    PACKING_Q,
    PREPARATION_Q,
    SALE_PENDING_Q,
    certificate_due_date_for,
)
from inquiries.models import Inquiry, Sale
from .models import Reminder
from accounts.models import ADMIN_ROLE_ID, RM_ROLE_ID

# ===================== ADJUST TO YOUR PROJECT (only place) =====================
S = Inquiry.Status
ST_TOUCHBASE, ST_TOUCHBASE_FU = S.TOUCHBASE, S.TOUCHBASE_FOLLOWUP
ST_ACTIVE, ST_NURTURE = S.ACTIVE_CONVERSATIONS, S.NURTURE
ST_WON, ST_LOST = S.WON, S.LOST
NEXT_FOLLOW_UP_FIELD = "next_follow_up"  # Inquiry follow-up date field
EMAIL_PENDING_VALUE = "Pending"  # Sale.email_status while the RM email is not sent
READY_STATUSES = ("With Artist", "Commission")
READY_DATE_FIELD = "commission_ready_date"
SaleProduct = Sale._meta.get_field("products").related_model  # the sale's product model


def role_name(user):
    role = getattr(user, "role", None)
    return (getattr(role, "name", "") or "").strip().lower()


def is_admin(user):
    return getattr(user, "role_id", None) == ADMIN_ROLE_ID or getattr(
        user, "is_superuser", False
    )


def is_rm(user):
    return getattr(user, "role_id", None) == RM_ROLE_ID


def is_gallery_manager(user):
    return role_name(user) == "gallery manager"


# ================================================================================

CLOSED = (ST_WON, ST_LOST)
DONE_REMINDER_DAYS = 30


def _date(value):
    """date or datetime -> 'YYYY-MM-DD' in local time."""
    if value is None:
        return None
    if hasattr(value, "hour"):
        value = timezone.localtime(value).date()
    return value.isoformat()


def _name(obj):
    return getattr(obj, "name", None) if obj else None


def _product_name(product):
    for field in ("product_name", "name", "title"):
        if getattr(product, field, None):
            return getattr(product, field)
    return "product"


def _item(
    item_id, kind, title, customer, due, priority, link_type, link_id, label, tab=None
):
    return {
        "id": item_id,
        "kind": kind,
        "title": title,
        "customerName": customer,
        "dueDate": due,
        "dueTime": None,
        "priority": priority or "Normal",
        "done": False,
        "note": None,
        "link": {"type": link_type, "id": str(link_id), "label": label, "tab": tab},
    }


def _inquiry_item(kind, inq, title, due, tab=None):
    return _item(
        f"sys-{kind.lower().replace('_', '-')}-inq-{inq.id}",
        kind,
        title,
        _name(inq.customer),
        due,
        inq.priority,
        "inquiry",
        inq.id,
        inq.code,
        tab,
    )


# ------------------------------- Admin -------------------------------
def admin_items():
    items = []
    base = Inquiry.objects.exclude(status__in=CLOSED).select_related("customer", "rm")

    for inq in base.filter(rm__isnull=True):  # UNASSIGNED_INQUIRY
        items.append(
            _inquiry_item(
                "UNASSIGNED_INQUIRY", inq, f"Assign {inq.code}", _date(inq.created_at)
            )
        )

    now = timezone.now()
    overdue = base.filter(rm__isnull=False, **{f"{NEXT_FOLLOW_UP_FIELD}__lt": now})
    for inq in overdue:  # FOLLOWUP (overdue)
        items.append(
            _inquiry_item(
                "FOLLOWUP",
                inq,
                f"Overdue follow-up: {_name(inq.rm)}",
                _date(getattr(inq, NEXT_FOLLOW_UP_FIELD)),
            )
        )
    return items


# --------------------------------- RM ---------------------------------
def rm_items(user):
    items = []
    inquiries = Inquiry.objects.filter(
        rm=user, status__in=[ST_TOUCHBASE, ST_TOUCHBASE_FU, ST_ACTIVE, ST_NURTURE]
    ).select_related("customer")

    followups = {  # status -> (kind, title, tab)
        ST_TOUCHBASE_FU: ("FOLLOWUP", "Follow up", "followup"),
        ST_ACTIVE: ("ACTIVE_FOLLOWUP", "Continue conversation", "active"),
        ST_NURTURE: ("NURTURE_FOLLOWUP", "Nurture follow-up", "nurture"),
    }
    for inq in inquiries:
        if inq.status == ST_TOUCHBASE:  # TOUCHBASE_PENDING
            items.append(
                _inquiry_item(
                    "TOUCHBASE_PENDING",
                    inq,
                    "Do touchbase",
                    _date(inq.assigned_on or inq.created_at),
                    "touchbase",
                )
            )
            continue
        kind, title, tab = followups[inq.status]
        follow_date = getattr(inq, NEXT_FOLLOW_UP_FIELD)
        if follow_date is None:  # no new date -> removed
            continue
        items.append(_inquiry_item(kind, inq, title, _date(follow_date), tab))
    return items


# ----------------------------- Gallery Manager -----------------------------
def gallery_manager_items():
    items = []
    sale_related = ("inquiry__customer",)

    def cust(sale):
        return _name(sale.inquiry.customer)

    # RM_EMAIL_PENDING (High)
    for sale in Sale.objects.filter(email_status=EMAIL_PENDING_VALUE).select_related(
        *sale_related
    ):
        items.append(
            _item(
                f"sys-rm-email-pending-sale-{sale.id}",
                "RM_EMAIL_PENDING",
                "RM email pending",
                cust(sale),
                _date(sale.sale_date),
                "High",
                "sale",
                sale.id,
                sale.code,
            )
        )

    # ORDER_TO_CREATE: In Stock products not yet ordered
    for sale in (
        Sale.objects.filter(SALE_PENDING_Q).select_related(*sale_related).distinct()
    ):
        items.append(
            _item(
                f"sys-order-to-create-sale-{sale.id}",
                "ORDER_TO_CREATE",
                "Create order",
                cust(sale),
                _date(sale.sale_date),
                "Normal",
                "sale",
                sale.id,
                sale.code,
            )
        )

    # DISPATCH_DUE (High): not dispatched, required shipment date set
    orders = Order.objects.filter(
        PREPARATION_Q | PACKING_Q, sale__required_shipment_date__isnull=False
    ).select_related("sale__inquiry__customer")
    for order in orders:
        items.append(
            _item(
                f"sys-dispatch-due-order-{order.id}",
                "DISPATCH_DUE",
                "Dispatch order",
                cust(order.sale),
                _date(order.sale.required_shipment_date),
                "High",
                "order",
                order.id,
                order.order_number,
            )
        )

    # CERTIFICATE_DUE: separate certificate not sent (latest date if snoozed)
    for order in Order.objects.filter(CERTIFICATE_DUE_BASE_Q).select_related(
        "sale__inquiry__customer"
    ):
        due = certificate_due_date_for(order)
        if due is None:
            continue
        items.append(
            _item(
                f"sys-certificate-due-order-{order.id}",
                "CERTIFICATE_DUE",
                "Send certificate",
                cust(order.sale),
                due.isoformat(),
                "Normal",
                "order",
                order.id,
                order.order_number,
            )
        )

    # READY_DATE: With Artist / Commission products not ready
    products = SaleProduct.objects.filter(
        status__in=READY_STATUSES, **{f"{READY_DATE_FIELD}__isnull": False}
    ).select_related("sale__inquiry__customer")
    for product in products:
        sale = product.sale
        items.append(
            _item(
                f"sys-ready-date-product-{product.id}",
                "READY_DATE",
                f"Ready date: {_product_name(product)}",
                cust(sale),
                _date(getattr(product, READY_DATE_FIELD)),
                "Normal",
                "sale",
                sale.id,
                sale.code,
            )
        )
    return items


def system_items(user):
    if is_admin(user):
        return admin_items()
    if is_rm(user):
        return rm_items(user)
    if is_gallery_manager(user):
        return gallery_manager_items()
    return []


# ------------------------------- Reminders -------------------------------
def resolve_link(reminder):
    """-> (customerName, link dict or None). Label is the record's number."""
    if not reminder.link_type or not reminder.link_id:
        return None, None
    pk, kind = reminder.link_id, reminder.link_type
    if kind == "inquiry":
        obj = Inquiry.objects.filter(pk=pk).select_related("customer").first()
        if obj is None:
            return None, None
        name = _name(obj.customer)
        label = f"{obj.code} - {name}" if name else obj.code
    elif kind == "sale":
        obj = Sale.objects.filter(pk=pk).select_related("inquiry__customer").first()
        if obj is None:
            return None, None
        name, label = _name(obj.inquiry.customer), obj.code
    else:
        obj = (
            Order.objects.filter(pk=pk)
            .select_related("sale__inquiry__customer")
            .first()
        )
        if obj is None:
            return None, None
        name, label = _name(obj.sale.inquiry.customer), obj.order_number
    return name, {"type": kind, "id": str(pk), "label": label, "tab": None}


def reminder_item(reminder):
    customer, link = resolve_link(reminder)
    return {
        "id": f"td-{reminder.pk}",
        "kind": "REMINDER",
        "title": reminder.title,
        "customerName": customer,
        "dueDate": reminder.due_date.isoformat(),
        "dueTime": reminder.due_time.strftime("%H:%M") if reminder.due_time else None,
        "priority": reminder.priority,
        "done": reminder.done,
        "note": reminder.note or None,
        "link": link,
    }


def reminders_for(user):
    since = timezone.now() - timedelta(days=DONE_REMINDER_DAYS)
    qs = Reminder.objects.filter(owner=user).filter(
        Q(done=False) | Q(done_at__gte=since)
    )
    return [reminder_item(r) for r in qs]
