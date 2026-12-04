import hmac
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import URLValidator
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from .models import Customer, Inquiry, InquiryActivity

MAX_CODE_ATTEMPTS = 3
DUPLICATE_WINDOW_MINUTES = 10
WEBSITE_SOURCE = "Website"
REQ_PRICE_TYPE = "req_price"
ACTIVITY_DESCRIPTION = "Inquiry created from website (Request Price)"

_PHONE_NOISE = re.compile(r"[\s\-.()]")
_PHONE_VALID = re.compile(r"\+?\d{6,15}")
_url_validator = URLValidator(schemes=["http", "https"])


# ---------------------------------------------------------------------------
# Rule 1: X-API-Key (constant-time). Missing / wrong / not configured = 401.
# Runs before the throttle and before any validation.
# ---------------------------------------------------------------------------
class WebsiteAPIKeyAuthentication(BaseAuthentication):
    def authenticate(self, request):
        expected = getattr(settings, "WEBSITE_INQUIRY_API_KEY", "") or ""
        supplied = request.headers.get("X-API-Key", "") or ""

        if (
            not expected
            or not supplied
            or not hmac.compare_digest(supplied.encode(), expected.encode())
        ):
            raise AuthenticationFailed("Invalid or missing API key.")

        return (AnonymousUser(), None)

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403).
        return "X-API-Key"


# ---------------------------------------------------------------------------
# Rule 2: 30 requests per minute per IP -> 429.
# ---------------------------------------------------------------------------
class WebsiteInquiryThrottle(SimpleRateThrottle):
    scope = "website_inquiry"

    def get_rate(self):
        rates = api_settings.DEFAULT_THROTTLE_RATES or {}
        return rates.get(self.scope) or "30/min"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


# ---------------------------------------------------------------------------
# Rules 3 and 4: field validation. Website (snake_case) names, as sent.
# ---------------------------------------------------------------------------
class WebsiteInquirySerializer(serializers.Serializer):
    action = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    type = serializers.ChoiceField(choices=[REQ_PRICE_TYPE])
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(
        required=False, allow_blank=True, allow_null=True, max_length=254
    )
    mobile = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=20
    )
    city = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=150
    )
    zipcode = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=20
    )
    comment = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=1000
    )
    for_product = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=255
    )
    for_product_link = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=500
    )
    website_ref = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=50
    )

    def validate_email(self, value):
        return (value or "").strip().lower()

    def validate_mobile(self, value):
        cleaned = _PHONE_NOISE.sub("", value or "")
        if cleaned and not _PHONE_VALID.fullmatch(cleaned):
            raise serializers.ValidationError("Enter a valid mobile number.")
        return cleaned

    def validate_for_product_link(self, value):
        # The CRM removes spaces (even inside the link).
        cleaned = re.sub(r"\s+", "", value or "")
        if not cleaned:
            return ""
        try:
            _url_validator(cleaned)
        except DjangoValidationError:
            raise serializers.ValidationError("Enter a valid URL.")
        return cleaned

    def validate_website_ref(self, value):
        return (value or "").strip()

    def validate(self, attrs):
        for key in ("city", "zipcode", "comment", "for_product"):
            attrs[key] = (attrs.get(key) or "").strip()
        attrs.setdefault("email", "")
        attrs.setdefault("mobile", "")
        attrs.setdefault("for_product_link", "")
        attrs.setdefault("website_ref", "")

        # Runs only when every field above is valid, so this error always
        # comes alone, never together with other field errors.
        if not attrs["email"] and not attrs["mobile"]:
            raise serializers.ValidationError(
                {"email": ["Either email or mobile is required."]}
            )
        return attrs


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _next_code(model, prefix, width):
    """Same generator as the CRM screens: INQ-00001 / CUST-0001 style."""
    last = model.objects.filter(code__startswith=prefix).order_by("-code").first()
    number = 1
    if last and last.code:
        try:
            number = int(last.code.split("-")[-1]) + 1
        except (ValueError, IndexError):
            pass
    return f"{prefix}{number:0{width}d}"


def _build_requirement_and_notes(data):
    """Assumed mapping (Field Mapping tab not available) - change here only."""
    product = data["for_product"]
    requirement = f"Request Price: {product}" if product else "Request Price"
    requirement = requirement[:500]

    notes = data["comment"]
    if data["for_product_link"]:
        with_link = (
            f"{notes}\nProduct link: {data['for_product_link']}"
            if notes
            else f"Product link: {data['for_product_link']}"
        )
        if len(with_link) <= 1000:
            notes = with_link
    return requirement, notes[:1000]


def _find_customer(email, mobile):
    """Rule 5: email (case-insensitive) first, then exact phone. First match wins."""
    customer = None
    if email:
        customer = (
            Customer.objects.filter(email__iexact=email).order_by("created_at").first()
        )
    if customer is None and mobile:
        customer = Customer.objects.filter(phone=mobile).order_by("created_at").first()
    return customer


def _fill_empty_fields(customer, data):
    """Rule 6: never change the name; fill only fields that are EMPTY."""
    changed = []
    if data["email"] and not customer.email:
        customer.email = data["email"]
        changed.append("email")
    if (
        data["mobile"]
        and not customer.phone
        and not Customer.objects.filter(phone=data["mobile"])
        .exclude(pk=customer.pk)
        .exists()
    ):
        customer.phone = data["mobile"]
        changed.append("phone")
    if data["city"] and not customer.location:
        customer.location = data["city"]
        changed.append("location")
    if data["zipcode"] and not customer.pin:
        customer.pin = data["zipcode"]
        changed.append("pin")
    if changed:
        customer.save(update_fields=changed + ["updated_at"])


def _create_customer(data):
    """Rule 7. Returns None if a unique code could not be allocated."""
    for _ in range(MAX_CODE_ATTEMPTS):
        try:
            with transaction.atomic():
                return Customer.objects.create(
                    code=_next_code(Customer, "CUST-", 4),
                    name=data["name"].strip(),
                    email=data["email"],
                    phone=data["mobile"],
                    location=data["city"],
                    pin=data["zipcode"],
                    customer_type="Prospect",
                    status="Active",
                    source=WEBSITE_SOURCE,
                )
        except IntegrityError:
            continue
    return None


def _create_inquiry(customer, data, requirement, notes, customer_created):
    """Rules 9, 10, 11: inquiry + timeline entry saved together, retry on clash."""
    for _ in range(MAX_CODE_ATTEMPTS):
        try:
            with transaction.atomic():
                inquiry = Inquiry.objects.create(
                    code=_next_code(Inquiry, "INQ-", 5),
                    customer=customer,
                    inquiry_type=Inquiry.InquiryType.PRODUCT,
                    requirement=requirement,
                    quantity=1,
                    value=None,
                    source=Inquiry.Source.WEBSITE,
                    priority=Inquiry.Priority.NORMAL,
                    status=Inquiry.Status.TOUCHBASE,
                    rm=None,
                    assigned_on=None,
                    notes=notes,
                )
                InquiryActivity.objects.create(
                    inquiry=inquiry,
                    action="created",
                    description=ACTIVITY_DESCRIPTION,
                    created_by=None,
                    metadata={
                        "code": inquiry.code,
                        "status": inquiry.status,
                        "source": inquiry.source,
                        "websiteType": data["type"],
                        "websiteRef": data["for_product"] or None,
                        "productUrl": data["for_product_link"] or None,
                        "customerCreated": customer_created,
                        "websiteRef": data["website_ref"] or None,
                    },
                )
                return inquiry
        except IntegrityError:
            continue
    return None


# ---------------------------------------------------------------------------
# The endpoint
# ---------------------------------------------------------------------------
class WebsiteInquiryView(APIView):
    """
    POST /api/v1/public/website-inquiry/
    Server to server (thewhitepeacock ajax.php). Header X-API-Key. No login token.
    Form-encoded or JSON. Website field names (snake_case).
    """

    authentication_classes = [WebsiteAPIKeyAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [WebsiteInquiryThrottle]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def post(self, request):
        serializer = WebsiteInquirySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)  # Rules 3-4 -> 400
        data = serializer.validated_data

        # Rules 5-7: find / update / create the customer (kept even if the
        # inquiry step fails).
        customer = _find_customer(data["email"], data["mobile"])
        if customer is not None:
            customer_created = False
            _fill_empty_fields(customer, data)
        else:
            customer = _create_customer(data)
            if customer is None:
                return Response(
                    {"detail": "Could not create inquiry, retry."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            customer_created = True

        requirement, notes = _build_requirement_and_notes(data)

        # Rule 8: duplicate guard (same customer, Website, same requirement, 10 min).
        cutoff = timezone.now() - timedelta(minutes=DUPLICATE_WINDOW_MINUTES)
        existing = (
            Inquiry.objects.filter(
                customer=customer,
                source=Inquiry.Source.WEBSITE,
                requirement=requirement,
                created_at__gte=cutoff,
            )
            .order_by("-created_at")
            .first()
        )
        if existing is not None:
            return Response(
                {"id": str(existing.id), "code": existing.code, "duplicate": True},
                status=status.HTTP_200_OK,
            )

        inquiry = _create_inquiry(customer, data, requirement, notes, customer_created)
        if inquiry is None:
            return Response(
                {"detail": "Could not create inquiry, retry."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        # Rule 12
        return Response(
            {
                "id": str(inquiry.id),
                "code": inquiry.code,
                "customerId": str(customer.id),
                "customerCode": customer.code,
                "customerCreated": customer_created,
                "duplicate": False,
            },
            status=status.HTTP_201_CREATED,
        )
