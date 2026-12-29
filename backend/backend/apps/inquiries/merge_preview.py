from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .match import compute_matches
from .models import Customer, Inquiry

# (API field name, Customer model attribute)
ALWAYS_FIELDS = (("name", "name"), ("phone", "phone"), ("email", "email"))
OPTIONAL_FIELDS = (  # included only when received on the inquiry
    ("altPhone", "alt_phone"),
    ("address1", "address1"),
    ("address2", "address2"),
    ("location", "location"),
    ("state", "state"),
    ("pin", "pin"),
    ("country", "country"),
)


def _clean(value):
    value = "" if value is None else str(value).strip()
    return value or None


class InquiryMergePreviewView(APIView):
    """GET /crm/inquiries/{id}/merge-preview/ (customers.edit)"""

    permission_classes = [IsAuthenticated]

    def get(self, request, inquiry_id):
        if not request.user.can("customers", "edit"):
            raise PermissionDenied("You do not have permission to merge customers.")

        inquiry = (
            Inquiry.objects.select_related("customer").filter(pk=inquiry_id).first()
        )
        if inquiry is None:
            raise NotFound("Inquiry not found.")

        match = compute_matches([inquiry]).get(inquiry.pk)
        if match is None:  # no match, merged, or kept separate
            raise NotFound("No matching customer for this inquiry.")

        existing = Customer.objects.get(pk=match["customerId"])
        incoming = inquiry.customer  # the data as received

        fields = []
        for api_name, attr in ALWAYS_FIELDS:
            fields.append(
                {
                    "field": api_name,
                    "existing": _clean(getattr(existing, attr)),
                    "incoming": _clean(getattr(incoming, attr)),
                }
            )
        for api_name, attr in OPTIONAL_FIELDS:
            received = _clean(getattr(incoming, attr))
            if received is not None:
                fields.append(
                    {
                        "field": api_name,
                        "existing": _clean(getattr(existing, attr)),
                        "incoming": received,
                    }
                )

        return Response(
            {
                "customer": {
                    "id": str(existing.id),
                    "code": existing.code,
                    "name": existing.name,
                },
                "fields": fields,
            }
        )
