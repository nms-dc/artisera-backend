from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import RM_ROLE_ID
from inquiries.models import Customer, Inquiry
from .changes import PAGE_SIZES, changes_page
from .services import build_history


def _customer_for(request, customer_id):
    """404 unknown customer; 403 no customers.view, or an RM who does not own it."""
    customer = Customer.objects.filter(pk=customer_id).first()
    if customer is None:
        raise NotFound("Customer not found.")
    user = request.user
    if not user.can("customers", "view"):
        raise PermissionDenied("You do not have permission to view customers.")
    if (
        getattr(user, "role_id", None) == RM_ROLE_ID
        and customer.rm_id != user.id
        and not Inquiry.objects.filter(customer=customer, rm=user).exists()
    ):
        raise PermissionDenied("You can only view your own customers.")
    return customer


class CustomerHistoryView(APIView):
    """GET /crm/customers/{id}/history/"""

    permission_classes = [IsAuthenticated]

    def get(self, request, customer_id):
        return Response(build_history(_customer_for(request, customer_id)))


class CustomerHistoryChangesView(APIView):
    """GET /crm/customers/{id}/history/changes/?page=&pageSize=&field=&userId="""

    permission_classes = [IsAuthenticated]

    def get(self, request, customer_id):
        customer = _customer_for(request, customer_id)
        p = request.query_params
        get = lambda k: (p.get(k) or "").strip() or None

        try:
            page = int(get("page") or 1)
            page_size = int(get("pageSize") or 10)
            if page < 1 or page_size not in PAGE_SIZES:
                raise ValueError
        except ValueError:
            return Response(
                {
                    "detail": f"page must be >= 1 and pageSize one of {', '.join(map(str, PAGE_SIZES))}."
                },
                status=400,
            )

        try:
            count, results = changes_page(
                customer,
                field=get("field"),
                user_id=get("userId"),
                page=page,
                page_size=page_size,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)

        return Response(
            {"count": count, "page": page, "pageSize": page_size, "results": results}
        )
