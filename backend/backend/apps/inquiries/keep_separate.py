from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Customer, CustomerMatchDismissal, Inquiry


class InquiryKeepSeparateView(APIView):
    """POST /crm/inquiries/{id}/keep-separate/  (customers.edit)
    {"customerId": "<the suggested customer>"}"""

    permission_classes = [IsAuthenticated]

    def post(self, request, inquiry_id):
        user = request.user
        if not user.can("customers", "edit"):
            raise PermissionDenied(
                "You do not have permission to review customer matches."
            )

        field = serializers.UUIDField(required=True)
        try:
            customer_id = field.run_validation(request.data.get("customerId"))
        except serializers.ValidationError as exc:
            raise serializers.ValidationError({"customerId": exc.detail})

        with transaction.atomic():
            inquiry = (
                Inquiry.objects.select_for_update()
                .select_related("customer")
                .filter(pk=inquiry_id)
                .first()
            )
            if inquiry is None:
                raise NotFound("Inquiry not found.")
            other = Customer.objects.filter(pk=customer_id).first()
            if other is None:
                raise NotFound("Customer not found.")

            if inquiry.match_resolved or inquiry.customer_id == other.id:
                return Response(
                    {"detail": "This inquiry is already merged."}, status=409
                )

            # The inquiry stays on its own customer (it always has one).
            # Remember the pair so it is never suggested again, for any inquiry.
            first, second = sorted([inquiry.customer_id, other.id], key=str)
            CustomerMatchDismissal.objects.get_or_create(
                customer_a_id=first,
                customer_b_id=second,
                defaults={"created_by": user},
            )
            inquiry.match_resolved = True  # match is null in the list now
            inquiry.save(update_fields=["match_resolved", "updated_at"])

        return Response({}, status=200)
