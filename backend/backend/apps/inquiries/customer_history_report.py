import io
from datetime import datetime, timezone as dt_tz

from django.db.models import Count, Max, Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.exceptions import NotFound
from gallery.models import Order
from .models import Customer, Inquiry, InquiryActivity, Sale
from .serializers import derive_customer_type  # (total, won) -> type

# ===================== ADJUST THESE TO YOUR MODELS (only place) =====================
S_NURTURE, S_TOUCHBASE, S_ACTIVE = (
    "Nurture",
    "Touchbase Follow-up",
    "Active Conversations",
)
S_WON, S_LOST = "Won", "Lost"
ALL_STATUSES = (S_NURTURE, S_TOUCHBASE, S_ACTIVE, S_WON, S_LOST)
SALE_AMOUNT_FIELD = "total_amount"  # Sale field holding the deal value
CUSTOMER_LOCATION_FIELD = "location"  # Customer city field
DORMANT_DAYS = 90
CLIENT_TYPES = ("Client", "Repeat Client")
CUSTOMER_TYPES = ("Prospect", "Repeat Prospect", "Client", "Repeat Client")


def is_rm(user):
    """True when the user is an RM. ADJUST to your role check."""
    from accounts.constants import RM_ROLE_ID

    return getattr(user, "role_id", None) == RM_ROLE_ID


# ====================================================================================

ORDERING_FIELDS = {
    "name": "name",
    "totalInquiries": "totalInquiries",
    "won": "won",
    "lost": "lost",
    "winRate": "winRate",
    "totalRevenue": "totalRevenue",
    "avgDealValue": "avgDealValue",
    "largestDeal": "largestDeal",
    "firstInquiryAt": "firstInquiryAt",
    "lastActivityAt": "lastActivityAt",
    "daysSinceLastActivity": "daysSinceLastActivity",
    "ordersCount": "ordersCount",
    "lastOrderAt": "lastOrderAt",
}


def _iso(dt):
    if dt is None:
        return None
    return dt.astimezone(dt_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _money(value):
    value = float(value or 0)
    return int(value) if value == int(value) else round(value, 2)


def _won_q():
    return Q(status=S_WON)


class CustomerHistoryReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return self.build(request)

    def build(self, request, export=False):
        """export=False -> paginated Response.
        export=True  -> (all rows, summary), or a Response on a validation error."""
        p = request.query_params
        get = lambda k: (p.get(k) or "").strip() or None  # empty string = not sent

        # ---------- validation ----------
        errors = {}
        date_from = date_to = None
        for key in ("from", "to"):
            raw = get(key)
            if raw:
                parsed = parse_date(raw[:10])
                if parsed is None:
                    errors[key] = ["Use YYYY-MM-DD."]
                elif key == "from":
                    date_from = parsed
                else:
                    date_to = parsed
        if date_from and date_to and date_from > date_to:
            errors["from"] = ["'from' cannot be after 'to'."]

        status = get("status")
        if status:
            match = [s for s in ALL_STATUSES if s.lower() == status.lower()]
            if match:
                status = match[0]
            else:
                errors["status"] = [f"Must be one of: {', '.join(ALL_STATUSES)}."]

        customer_type = get("customerType")
        if customer_type:
            match = [
                t
                for t in CUSTOMER_TYPES + ("Customer",)  # legacy "Customer" = any won
                if t.lower() == customer_type.lower()
            ]
            if match:
                customer_type = match[0]
            else:
                errors["customerType"] = [
                    f"Must be one of: {', '.join(CUSTOMER_TYPES)}."
                ]

        ordering = get("ordering") or "-lastActivityAt"
        order_key = ordering.lstrip("-")
        if order_key not in ORDERING_FIELDS:
            errors["ordering"] = [f"Allowed: {', '.join(ORDERING_FIELDS)}."]

        page, page_size = 1, 10
        if not export:  # export ignores page / pageSize
            try:
                page = int(get("page") or 1)
                page_size = int(get("pageSize") or 10)
                if page < 1 or not 1 <= page_size <= 100:
                    raise ValueError
            except ValueError:
                errors["page"] = ["page must be >= 1 and pageSize between 1 and 100."]
        if errors:
            return Response(errors, status=400)

        # ---------- scope: filtered inquiries ----------
        inquiries = Inquiry.objects.filter(customer__isnull=False)
        if is_rm(request.user):
            inquiries = inquiries.filter(rm=request.user)  # rmId ignored for RM
        elif get("rmId"):
            inquiries = inquiries.filter(rm_id=get("rmId"))
        if date_from:
            inquiries = inquiries.filter(created_at__date__gte=date_from)
        if date_to:
            inquiries = inquiries.filter(created_at__date__lte=date_to)
        if status:
            customers_with_status = inquiries.filter(status=status).values(
                "customer_id"
            )
            inquiries = inquiries.filter(customer_id__in=customers_with_status)
        search = get("search")
        if search:
            inquiries = inquiries.filter(
                Q(customer__name__icontains=search)
                | Q(customer__code__icontains=search)
            )

        rows = list(
            inquiries.values(
                "id", "customer_id", "rm_id", "rm__name", "status", "created_at"
            ).order_by("created_at")
        )
        if not rows:
            empty = self._empty(page, page_size)
            return ([], empty["summary"]) if export else Response(empty)

        by_customer = {}
        inquiry_customer = {}
        for r in rows:
            by_customer.setdefault(r["customer_id"], []).append(r)
            inquiry_customer[r["id"]] = r["customer_id"]
        customer_ids = list(by_customer)

        # ---------- revenue, orders, activity ----------
        deal = {}  # customer -> list of sale amounts (Won inquiries only)
        for sale_inquiry, amount in Sale.objects.filter(
            inquiry__in=inquiries, inquiry__status=S_WON
        ).values_list("inquiry_id", SALE_AMOUNT_FIELD):
            deal.setdefault(inquiry_customer.get(sale_inquiry), []).append(
                float(amount or 0)
            )

        orders = {}  # customer -> [count, last created_at]
        for sale_inquiry, created in Order.objects.filter(
            sale__inquiry__in=inquiries
        ).values_list("sale__inquiry_id", "created_at"):
            c = inquiry_customer.get(sale_inquiry)
            slot = orders.setdefault(c, [0, None])
            slot[0] += 1
            slot[1] = created if slot[1] is None or created > slot[1] else slot[1]

        last_activity = {}
        for inquiry_id, latest in (
            InquiryActivity.objects.filter(inquiry__in=inquiries)
            .values("inquiry_id")
            .annotate(latest=Max("created_at"))
            .values_list("inquiry_id", "latest")
        ):
            c = inquiry_customer.get(inquiry_id)
            if latest and (c not in last_activity or latest > last_activity[c]):
                last_activity[c] = latest

        # all-time counts -> customerType (same rule as the customer APIs)
        all_time = {
            row["customer_id"]: row
            for row in Inquiry.objects.filter(customer_id__in=customer_ids)
            .values("customer_id")
            .annotate(total=Count("id"), won=Count("id", filter=_won_q()))
        }
        customers = {c.id: c for c in Customer.objects.filter(id__in=customer_ids)}

        today = timezone.localdate()
        results = []
        for cid, items in by_customer.items():
            cust = customers.get(cid)
            if cust is None:
                continue
            count = lambda s: sum(1 for i in items if i["status"] == s)
            won, lost, nurture = count(S_WON), count(S_LOST), count(S_NURTURE)
            total = len(items)
            amounts = deal.get(cid, [])
            revenue = sum(amounts)
            closed = won + lost
            ctype = derive_customer_type(all_time[cid]["total"], all_time[cid]["won"])

            # customerType filter (before summary, so the summary respects it)
            if customer_type == "Customer":
                if all_time[cid]["won"] < 1:
                    continue
            elif customer_type and ctype != customer_type:
                continue

            order_count, last_order = orders.get(cid, (0, None))
            candidates = [last_activity.get(cid), last_order, items[-1]["created_at"]]
            last_act = max(d for d in candidates if d is not None)
            days_since = (today - timezone.localtime(last_act).date()).days

            latest = items[-1]  # most recent inquiry's RM
            results.append(
                {
                    "customerId": str(cid),
                    "code": cust.code,
                    "name": cust.name,
                    "customerType": ctype,
                    "rm": (
                        {"id": str(latest["rm_id"]), "name": latest["rm__name"]}
                        if latest["rm_id"]
                        else None
                    ),
                    "location": getattr(cust, CUSTOMER_LOCATION_FIELD, None) or None,
                    "totalInquiries": total,
                    "open": total - won - lost - nurture,
                    "won": won,
                    "lost": lost,
                    "nurture": nurture,
                    "winRate": round(won / closed * 100, 1) if closed else None,
                    "totalRevenue": _money(revenue),
                    "avgDealValue": _money(revenue / len(amounts)) if amounts else 0,
                    "largestDeal": _money(max(amounts)) if amounts else 0,
                    "firstInquiryAt": _iso(items[0]["created_at"]),
                    "lastActivityAt": _iso(last_act),
                    "daysSinceLastActivity": days_since,
                    "ordersCount": order_count,
                    "lastOrderAt": _iso(last_order),
                    "dormant": ctype in CLIENT_TYPES and days_since >= DORMANT_DAYS,
                    "_status": [i["status"] for i in items],
                }
            )

        if not results:
            empty = self._empty(page, page_size)
            return ([], empty["summary"]) if export else Response(empty)

        # ---------- summary (all filtered customers, not just this page) ----------
        statuses = [s for r in results for s in r["_status"]]
        n = lambda *wanted: sum(1 for s in statuses if s in wanted)
        by_type = {t: 0 for t in CUSTOMER_TYPES}
        for r in results:
            by_type[r["customerType"]] = (
                by_type.get(r["customerType"], 0) + r["totalRevenue"]
            )
        summary = {
            "funnel": {  # cumulative: how far inquiries have progressed
                "inquiries": len(statuses),
                "touchbase": n(S_TOUCHBASE, S_ACTIVE, S_WON),
                "active": n(S_ACTIVE, S_WON),
                "won": n(S_WON),
            },
            "topCustomers": [
                {
                    "customerId": r["customerId"],
                    "name": r["name"],
                    "revenue": r["totalRevenue"],
                }
                for r in sorted(results, key=lambda r: -r["totalRevenue"])[:5]
                if r["totalRevenue"] > 0
            ],
            "revenueByType": [
                {"customerType": t, "revenue": _money(v)} for t, v in by_type.items()
            ],
            "dormantCount": sum(1 for r in results if r["dormant"]),
        }

        # ---------- ordering (nulls last, name tie-break) ----------
        reverse = ordering.startswith("-")
        field = ORDERING_FIELDS[order_key]
        with_value = [r for r in results if r[field] is not None]
        without = [r for r in results if r[field] is None]
        key = (lambda r: r[field].lower()) if field == "name" else (lambda r: r[field])
        with_value.sort(key=lambda r: r["name"].lower())
        with_value.sort(key=key, reverse=reverse)
        results = with_value + sorted(without, key=lambda r: r["name"].lower())

        if export:  # all rows, no pagination
            for r in results:
                r.pop("_status")
            return results, summary

        # ---------- pagination ----------
        start = (page - 1) * page_size
        page_rows = results[start : start + page_size]
        for r in page_rows:
            r.pop("_status")
        return Response(
            {
                "count": len(results),
                "page": page,
                "pageSize": page_size,
                "summary": summary,
                "results": page_rows,
            }
        )

    @staticmethod
    def _empty(page, page_size):
        return {
            "count": 0,
            "page": page,
            "pageSize": page_size,
            "summary": {
                "funnel": {"inquiries": 0, "touchbase": 0, "active": 0, "won": 0},
                "topCustomers": [],
                "revenueByType": [
                    {"customerType": t, "revenue": 0} for t in CUSTOMER_TYPES
                ],
                "dormantCount": 0,
            },
            "results": [],
        }


# ============================== Excel export ==============================
EXPORT_COLUMNS = [
    # (header, key, number format)
    ("Customer Code", "code", None),
    ("Name", "name", None),
    ("Customer Type", "customerType", None),
    ("RM", "rm", None),
    ("Location", "location", None),
    ("Total Inquiries", "totalInquiries", "0"),
    ("Open", "open", "0"),
    ("Won", "won", "0"),
    ("Lost", "lost", "0"),
    ("Nurture", "nurture", "0"),
    ("Win Rate (%)", "winRate", "0.0"),
    ("Total Revenue", "totalRevenue", "#,##0.00"),
    ("Avg Deal Value", "avgDealValue", "#,##0.00"),
    ("Largest Deal", "largestDeal", "#,##0.00"),
    ("First Inquiry", "firstInquiryAt", "dd-mmm-yyyy hh:mm"),
    ("Last Activity", "lastActivityAt", "dd-mmm-yyyy hh:mm"),
    ("Days Since Last Activity", "daysSinceLastActivity", "0"),
    ("Orders", "ordersCount", "0"),
    ("Last Order", "lastOrderAt", "dd-mmm-yyyy hh:mm"),
    ("Dormant", "dormant", None),
]
DATE_KEYS = {"firstInquiryAt", "lastActivityAt", "lastOrderAt"}


def _local_naive(iso_z):
    """'2026-12-08T10:00:00Z' -> naive datetime in the server time zone (for Excel)."""
    if not iso_z:
        return None
    aware = datetime.strptime(iso_z, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt_tz.utc)
    return timezone.localtime(aware).replace(tzinfo=None)


class CustomerHistoryReportExportView(CustomerHistoryReportView):
    """GET /crm/reports/customer-history/export/  (same filters, no page/pageSize)."""

    def get(self, request):
        result = self.build(request, export=True)
        if isinstance(result, Response):  # validation error -> 400
            return result
        results, _summary = result

        wb = Workbook()
        ws = wb.active
        ws.title = "Customer History"

        header_fill = PatternFill("solid", fgColor="1F2937")
        for col, (header, _key, _fmt) in enumerate(EXPORT_COLUMNS, start=1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = Alignment(
                horizontal="center", vertical="center", wrap_text=True
            )

        for row_idx, r in enumerate(results, start=2):
            for col, (_header, key, fmt) in enumerate(EXPORT_COLUMNS, start=1):
                value = r.get(key)
                if key == "rm":
                    value = (value or {}).get("name")
                elif key in DATE_KEYS:
                    value = _local_naive(value)
                elif key == "dormant":
                    value = "Yes" if value else "No"
                cell = ws.cell(row=row_idx, column=col, value=value)
                if fmt and value is not None:
                    cell.number_format = fmt

        for col, (header, _key, _fmt) in enumerate(EXPORT_COLUMNS, start=1):
            longest = max(
                [len(header)]
                + [
                    len(str(ws.cell(row=i, column=col).value or ""))
                    for i in range(2, min(ws.max_row, 200) + 1)
                ]
            )
            ws.column_dimensions[get_column_letter(col)].width = min(
                max(longest + 2, 10), 40
            )
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions

        buffer = io.BytesIO()
        wb.save(buffer)
        filename = f"customer-history-{timezone.localdate().isoformat()}.xlsx"
        response = HttpResponse(
            buffer.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


# ============================== Customer drawer ==============================
# ADJUST if your field names differ
INQUIRY_CODE_FIELD = "code"  # e.g. INQ-00002
INQUIRY_VALUE_FIELD = "value"  # may be null
SALE_CODE_FIELD = "code"  # e.g. SAL-00002
ORDER_NUMBER_FIELD = "order_number"  # e.g. SAL-00002-A


def _user_name(user):
    if user is None:
        return None
    return (
        getattr(user, "name", None)
        or (user.get_full_name() if hasattr(user, "get_full_name") else None)
        or None
    )


def _num(value):
    return None if value is None else _money(value)


class CustomerHistoryDetailView(APIView):
    """GET /crm/reports/customer-history/<customerId>/  (drawer)."""

    permission_classes = [IsAuthenticated]

    def get(self, request, customer_id):
        customer = Customer.objects.filter(id=customer_id).first()
        if customer is None:
            raise NotFound("Customer not found.")

        all_inquiries = Inquiry.objects.filter(customer=customer)
        rm_user = is_rm(request.user)
        scoped = all_inquiries.filter(rm=request.user) if rm_user else all_inquiries
        inquiries = list(scoped.select_related("rm").order_by("created_at"))
        if rm_user and not inquiries:
            raise NotFound("Customer not found.")  # RM can open only own customers

        inquiry_ids = [i.id for i in inquiries]
        by_id = {i.id: i for i in inquiries}

        # customerType: all-time counts, same rule as the customer APIs
        ctype = derive_customer_type(
            all_inquiries.count(), all_inquiries.filter(status=S_WON).count()
        )

        sales = list(
            Sale.objects.filter(inquiry_id__in=inquiry_ids, inquiry__status=S_WON)
            .select_related("inquiry__rm")
            .order_by("created_at")
        )
        sale_by_inquiry = {}
        for s in sales:
            sale_by_inquiry.setdefault(s.inquiry_id, s)

        activities = list(
            InquiryActivity.objects.filter(inquiry_id__in=inquiry_ids).order_by(
                "created_at"
            )
        )
        orders = list(
            Order.objects.filter(sale__in=sales).select_related("sale__inquiry__rm")
        )

        # ---------- inquiries ----------
        lost_closed = {}  # lost inquiry -> time of its last status change
        for a in activities:
            if a.kind == "status_changed":
                lost_closed[a.inquiry_id] = a.created_at

        inquiry_rows = []
        for i in reversed(inquiries):  # newest first
            sale = sale_by_inquiry.get(i.id)
            if i.status == S_WON:
                closed = sale.created_at if sale else getattr(i, "closed_at", None)
            elif i.status == S_LOST:
                closed = getattr(i, "closed_at", None) or lost_closed.get(i.id)
            else:
                closed = None
            inquiry_rows.append(
                {
                    "id": str(i.id),
                    "code": getattr(i, INQUIRY_CODE_FIELD, None),
                    "status": i.status,
                    "value": _num(getattr(i, INQUIRY_VALUE_FIELD, None)),
                    "rm": _user_name(i.rm),
                    "createdAt": _iso(i.created_at),
                    "closedAt": _iso(closed),
                }
            )

        # ---------- totals + revenue by month ----------
        month_revenue = {}
        total_revenue = 0.0
        for s in sales:
            amount = float(getattr(s, SALE_AMOUNT_FIELD, 0) or 0)
            total_revenue += amount
            month = timezone.localtime(s.created_at).strftime("%Y-%m")
            month_revenue[month] = month_revenue.get(month, 0) + amount

        totals = {
            "totalInquiries": len(inquiries),
            "won": sum(1 for i in inquiries if i.status == S_WON),
            "lost": sum(1 for i in inquiries if i.status == S_LOST),
            "totalRevenue": _money(total_revenue),
        }
        revenue_by_month = [
            {"month": m, "revenue": _money(v)} for m, v in sorted(month_revenue.items())
        ]

        # ---------- timeline ----------
        events = []

        def add(at, kind, title, by):
            if at is not None:
                events.append({"at": at, "kind": kind, "title": title, "by": by})

        for i in inquiries:
            code = getattr(i, INQUIRY_CODE_FIELD, None) or str(i.id)[:8]
            add(
                i.created_at,
                "Inquiry",
                f"{code} created",
                _user_name(getattr(i, "created_by", None)) or _user_name(i.rm),
            )

        for a in activities:
            actor = _user_name(getattr(a, "created_by", None))
            meta = getattr(a, "metadata", None) or {}
            if a.kind == "touchbase":
                method = meta.get("method")
                title = (
                    f"Touchbase via {method}"
                    if method
                    else (a.description or "Touchbase")
                )
                add(a.created_at, "Touchbase", title, actor)
            elif a.kind == "status_changed":
                if (meta.get("to") or meta.get("status")) == S_WON:
                    continue  # shown as the Sale event below
                add(a.created_at, "Status", a.description or "Status changed", actor)

        for s in sales:
            code = getattr(s, SALE_CODE_FIELD, None) or str(s.id)[:8]
            add(s.created_at, "Sale", f"{code} won", _user_name(s.inquiry.rm))

        for o in orders:
            number = getattr(o, ORDER_NUMBER_FIELD, None) or str(o.id)[:8]
            rm_name = _user_name(o.sale.inquiry.rm)
            add(o.created_at, "Order", f"Order {number} created", rm_name)
            add(o.actual_dispatch_date, "Delivery", f"Order {number} dispatched", None)
            add(
                o.received_at,
                "Delivery",
                f"Order {number} delivered",
                _user_name(getattr(o, "received_by", None)),
            )
            add(
                o.customer_received_at,
                "Delivery",
                f"Order {number} received by customer",
                None,
            )

        events.sort(key=lambda e: e["at"])
        for e in events:
            e["at"] = _iso(e["at"])

        return Response(
            {
                "customer": {
                    "id": str(customer.id),
                    "code": customer.code,
                    "name": customer.name,
                    "customerType": ctype,
                },
                "totals": totals,
                "inquiries": inquiry_rows,
                "revenueByMonth": revenue_by_month,
                "timeline": events,
            }
        )
