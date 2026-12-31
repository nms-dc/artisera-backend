import re

from django.db.models import Q, Value
from django.db.models.functions import Replace


def client_number_condition(queryset, search, path="inquiry__customer__"):
    """-> (queryset, Q) matching the customer's A number: A0424, a0424, A-0424, 0424.
    `path` is the route from the model you search to the customer."""
    condition = Q(**{f"{path}client_number__icontains": search})
    compact = re.sub(r"[\s\-]", "", search or "")
    if compact:
        queryset = queryset.annotate(
            _client_number_compact=Replace(
                f"{path}client_number", Value("-"), Value("")
            )
        )
        condition |= Q(_client_number_compact__icontains=compact)
    return queryset, condition


def customer_ref(customer):
    """The `customer` object for a row."""
    if customer is None:
        return None
    return {
        "id": str(customer.id),
        "code": customer.code,
        "clientNumber": customer.client_number or None,
        "name": customer.name,
    }
