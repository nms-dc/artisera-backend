from django.db import transaction
from django.db.models import ProtectedError
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from customer_audit.changes import record_note
from customer_audit.middleware import audit_note
from .models import Customer, Inquiry
from .serializers import CustomerUpdateSerializer

# Customer fields a merge may overwrite (API names, as in the merge preview)
MERGE_FIELDS = {
    "name",
    "phone",
    "email",
    "altPhone",
    "address1",
    "address2",
    "location",
    "state",
    "pin",
    "country",
}


class MergeConflict(Exception):
    pass


class InquiryMergeView(APIView):
    """POST /crm/inquiries/{id}/merge/  (customers.edit)
    {"customerId": "<existing customer>", "values": {"phone": "...", "location": "..."}}
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, inquiry_id):
        user = request.user
        if not user.can("customers", "edit"):
            raise PermissionDenied("You do not have permission to merge customers.")

        # ---- request shape (400) ----
        customer_id = serializers.UUIDField(required=True)
        try:
            customer_id = customer_id.run_validation(request.data.get("customerId"))
        except serializers.ValidationError as exc:
            raise serializers.ValidationError({"customerId": exc.detail})

        values = request.data.get("values", {})
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise serializers.ValidationError({"values": ["Must be an object."]})
        unknown = sorted(set(values) - MERGE_FIELDS)
        if unknown:
            raise serializers.ValidationError(
                {key: ["This field cannot be merged."] for key in unknown}
            )

        with transaction.atomic():  # everything below, or nothing
            inquiry = (
                Inquiry.objects.select_for_update()
                .select_related("customer")
                .filter(pk=inquiry_id)
                .first()
            )
            if inquiry is None:
                raise NotFound("Inquiry not found.")
            target = Customer.objects.select_for_update().filter(pk=customer_id).first()
            if target is None:
                raise NotFound("Customer not found.")

            if inquiry.match_resolved or inquiry.customer_id == target.id:
                return Response(
                    {"detail": "This inquiry is already merged."}, status=409
                )

            temp = inquiry.customer

            # 1. link the inquiry to the existing customer
            inquiry.customer = target
            inquiry.match_resolved = True  # match becomes null in the list
            inquiry.save(update_fields=["customer", "match_resolved", "updated_at"])

            # 2. remove the temporary customer created at intake. It is deleted
            #    before the values are checked, so its own phone/email cannot be
            #    reported as duplicates. A customer that still has other inquiries
            #    (or other records) is kept.
            if not Inquiry.objects.filter(customer=temp).exists():
                try:
                    with transaction.atomic():
                        temp.delete()
                except ProtectedError:
                    pass

            # 3. apply only the keys in `values` ({} is valid); errors roll back all
            note = f"Merged from {inquiry.code}"
            if values:
                serializer = CustomerUpdateSerializer(target, data=values, partial=True)
                serializer.is_valid(raise_exception=True)  # 400 {"phone": ["..."]}
                with audit_note(note):  # 4. audit entry + note
                    serializer.save()
            else:
                record_note(target, note, user=user)  # entry with no value change

        return Response({}, status=200)
