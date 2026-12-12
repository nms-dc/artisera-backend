from datetime import datetime, time, timedelta, timezone as dt_tz

from django.db.models import Count, Max
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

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


class CustomerHistoryReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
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

        ordering = get("ordering") or "-lastActivityAt"
        order_key = ordering.lstrip("-")
        if order_key not in ORDERING_FIELDS:
            errors["ordering"] = [f"Allowed: {', '.join(ORDERING_FIELDS)}."]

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
            from django.db.models import Q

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
            return Response(self._empty(page, page_size))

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

        # ---------- summary (all filtered customers, not just this page) ----------
        statuses = [s for r in results for s in r["_status"]]
        n = lambda *wanted: sum(1 for s in statuses if s in wanted)
        by_type = {
            t: 0 for t in ("Prospect", "Repeat Prospect", "Client", "Repeat Client")
        }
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

        # ---------- ordering (nulls last, name tie-break) + pagination ----------
        reverse = ordering.startswith("-")
        field = ORDERING_FIELDS[order_key]
        with_value = [r for r in results if r[field] is not None]
        without = [r for r in results if r[field] is None]
        key = (lambda r: r[field].lower()) if field == "name" else (lambda r: r[field])
        with_value.sort(key=lambda r: r["name"].lower())
        with_value.sort(key=key, reverse=reverse)
        results = with_value + sorted(without, key=lambda r: r["name"].lower())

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
                    {"customerType": t, "revenue": 0}
                    for t in ("Prospect", "Repeat Prospect", "Client", "Repeat Client")
                ],
                "dormantCount": 0,
            },
            "results": [],
        }


def _won_q():
    from django.db.models import Q

    return Q(status=S_WON)
