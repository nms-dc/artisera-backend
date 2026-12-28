from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import RM_ROLE_ID
from inquiries.models import Customer, Inquiry
from .services import build_history


class CustomerHistoryView(APIView):
    """GET /crm/customers/{id}/history/"""

    permission_classes = [IsAuthenticated]

    def get(self, request, customer_id):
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

        return Response(build_history(customer))
