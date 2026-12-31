import re
from collections import defaultdict
from rest_framework.exceptions import APIException
from django.db.models import Func, Q, Value
from django.db.models.functions import Lower, Right, Trim

from .models import Customer, CustomerMatchDismissal


def norm_name(value):
    """Ignore case and extra spaces."""
    return " ".join((value or "").lower().split())


def norm_email(value):
    return (value or "").strip().lower()


def norm_phone(value):
    """Last 10 digits (ignores +91, spaces, dashes). Very short numbers never match."""
    digits = re.sub(r"\D", "", value or "")
    return digits[-10:] if len(digits) >= 6 else ""


def _regexp_replace(expression, pattern, replacement):
    return Func(
        expression,
        Value(pattern),
        Value(replacement),
        Value("g"),
        function="REGEXP_REPLACE",
    )


def compute_matches(inquiries):
    """
    {inquiry.pk: {"customerId", "customerCode", "matchedFields"}} for the given inquiries.
    Only a mismatch is returned: 1 or 2 of (name, phone, email) equal another customer.
    3 of 3 (merged by the BE) and 0 of 3 give no entry, so match is null.
    An inquiry that was merged or kept separate (match_resolved) gives no entry either,
    and a pair of customers that was kept separate is never suggested again.
    """
    todo = [i for i in inquiries if not i.match_resolved]
    if not todo:
        return {}

    keys, names, phones, emails = {}, set(), set(), set()
    for inquiry in todo:
        c = inquiry.customer
        n, p, e = norm_name(c.name), norm_phone(c.phone), norm_email(c.email)
        keys[inquiry.pk] = (c.pk, n, p, e)
        if n:
            names.add(n)
        if p:
            phones.add(p)
        if e:
            emails.add(e)
    if not (names or phones or emails):
        return {}

    condition = Q()
    if names:
        condition |= Q(n_name__in=names)
    if phones:
        condition |= Q(n_phone__in=phones)
    if emails:
        condition |= Q(n_email__in=emails)

    candidates = list(
        Customer.objects.annotate(
            n_name=Lower(_regexp_replace(Trim("name"), r"\s+", " ")),
            n_phone=Right(_regexp_replace("phone", r"\D", ""), 10),
            n_email=Lower(Trim("email")),
        )
        .filter(condition)
        .values("id", "code", "created_at", "n_name", "n_phone", "n_email")
    )

    # pairs a user already marked "not the same customer"
    own_ids = {k[0] for k in keys.values()}
    dismissed = defaultdict(set)
    for a, b in CustomerMatchDismissal.objects.filter(
        Q(customer_a_id__in=own_ids) | Q(customer_b_id__in=own_ids)
    ).values_list("customer_a_id", "customer_b_id"):
        dismissed[a].add(b)
        dismissed[b].add(a)

    result = {}
    for inquiry in todo:
        own_id, n, p, e = keys[inquiry.pk]
        best = None
        for c in candidates:
            if c["id"] == own_id or c["id"] in dismissed.get(own_id, ()):
                continue  # own customer, or kept separate
            fields = []
            if n and c["n_name"] == n:
                fields.append("name")
            if p and c["n_phone"] == p:
                fields.append("phone")
            if e and c["n_email"] == e:
                fields.append("email")
            if not fields or len(fields) == 3:
                continue
            rank = (-len(fields), c["created_at"])  # most fields, then oldest
            if best is None or rank < best[0]:
                best = (rank, c, fields)
        if best:
            _, c, fields = best
            result[inquiry.pk] = {
                "customerId": str(c["id"]),
                "customerCode": c["code"],
                "matchedFields": fields,
            }
    return result


class MatchNotResolved(APIException):
    status_code = 409
    default_detail = "Resolve the customer match before assigning an RM."
    default_code = "match_not_resolved"


def ensure_match_resolved(inquiry, unassigned_only=True):
    """Raise 409 while the inquiry has a customer mismatch.
    unassigned_only=True  : only an unassigned inquiry is blocked (assign endpoint, PUT).
    unassigned_only=False : blocked whatever its RM (PATCH that contains rmId)."""
    if unassigned_only and inquiry.rm_id is not None:
        return
    if compute_matches([inquiry]):
        raise MatchNotResolved()


def ensure_bulk_match_resolved(inquiry_ids, unassigned_only=False):
    """Bulk reassign: if ANY of the inquiries still has a customer mismatch,
    raise 409 so the caller changes nothing."""
    valid = []
    for value in inquiry_ids or []:
        try:
            valid.append(uuid.UUID(str(value)))
        except ValueError:
            continue  # unknown ids are left to the view's own handling
    if not valid:
        return
    inquiries = Inquiry.objects.select_related("customer").filter(pk__in=valid)
    if unassigned_only:
        inquiries = inquiries.filter(rm__isnull=True)
    inquiries = list(inquiries)
    if inquiries and compute_matches(inquiries):  # one batch query for all ids
        raise MatchNotResolved()
