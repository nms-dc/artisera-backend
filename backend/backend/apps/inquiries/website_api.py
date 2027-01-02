import hmac
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import FieldDoesNotExist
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
from django.db.models.functions import Lower, Right, Trim
from customer_audit.changes import record_note
from customer_audit.middleware import audit_note
from .match import _regexp_replace, norm_email, norm_name, norm_phone

MAX_CODE_ATTEMPTS = 3
DUPLICATE_WINDOW_MINUTES = 10
WEBSITE_SOURCE = "Website"
NOTES_MAX = 1000

# Website `type` value -> requirement prefix (wiring sheet, section 2).
# To change a type value or add one, edit only this dict.
REQUEST_TYPES = {
    "req_price": "Request Price",
    "req_more_info": "Request More Information",
    "req_call_back": "Request Call Back",
    "req_similar_products": "Request for Similar Prices",
    "product_purchase": "Inquire for Purchase",  # value still "to be confirmed"
}
PURCHASE_TYPES = {"product_purchase"}
PURCHASE_ONLY_KEYS = ("add1", "add2", "state", "country", "isGift", "form_type")

_PHONE_NOISE = re.compile(r"[\s\-.()]")
_PHONE_VALID = re.compile(r"\+?\d{6,20}")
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
def _parse_gift(value):
    if value in (None, "", False, 0, "0", "false", "False", "no", "No"):
        return False
    if value in (True, 1, "1", "true", "True", "yes", "Yes"):
        return True
    raise serializers.ValidationError("isGift must be 0 or 1.")


class WebsiteInquirySerializer(serializers.Serializer):
    action = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    type = serializers.ChoiceField(choices=list(REQUEST_TYPES))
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
    # Inquire for Purchase only (ignored for the other four types)
    add1 = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=200
    )
    add2 = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=200
    )
    state = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=100
    )
    country = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=100
    )
    isGift = serializers.JSONField(required=False, allow_null=True)
    form_type = serializers.CharField(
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

        # Runs only when every field above is valid, so these errors always
        # come alone, never together with other field errors.
        if not attrs["email"] and not attrs["mobile"]:
            raise serializers.ValidationError(
                {"email": ["Either email or mobile is required."]}
            )

        if attrs["type"] in PURCHASE_TYPES:
            for key in ("add1", "add2", "state", "country", "form_type"):
                attrs[key] = (attrs.get(key) or "").strip()
            errors = {}
            if not attrs["add1"]:
                errors["add1"] = ["Address is required for a purchase inquiry."]
            try:
                attrs["isGift"] = _parse_gift(attrs.get("isGift"))
            except serializers.ValidationError as exc:
                errors["isGift"] = exc.detail
            if errors:
                raise serializers.ValidationError(errors)
            attrs["country"] = (
                attrs["country"] or "India"
            )  # CRM shows India if not sent
        else:
            for key in PURCHASE_ONLY_KEYS:  # ignored on the other four types
                attrs.pop(key, None)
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
    """requirement = '<Request label>: <product>'; notes = comment + product link
    (+ delivery address and gift flag for a purchase inquiry)."""
    label = REQUEST_TYPES[data["type"]]
    product = data["for_product"]
    requirement = f"{label}: {product}" if product else label
    requirement = requirement[:500]

    notes = data["comment"]
    if data["for_product_link"]:
        with_link = (
            f"{notes}\nProduct link: {data['for_product_link']}"
            if notes
            else f"Product link: {data['for_product_link']}"
        )
        if len(with_link) <= NOTES_MAX:
            notes = with_link

    if data["type"] in PURCHASE_TYPES:
        address = ", ".join(
            part
            for part in (
                data["add1"],
                data["add2"],
                data["city"],
                data["state"],
                data["zipcode"],
                data["country"],
            )
            if part
        )
        extra = (
            f"Delivery address: {address}\nGift: {'Yes' if data['isGift'] else 'No'}"
        )
        combined = f"{notes}\n{extra}" if notes else extra
        if len(combined) > NOTES_MAX:  # keep the address, shorten the rest
            keep = max(NOTES_MAX - len(extra) - 1, 0)
            head = notes[:keep].rstrip()
            combined = f"{head}\n{extra}" if head else extra
        notes = combined
    return requirement, notes[:NOTES_MAX]


def _find_exact_customer(data):
    """Auto-merge rule: name, phone AND email all equal (same normalisation as the
    merge suggestions: name ignores case/extra spaces, email ignores case, phone =
    last 10 digits). Returns the oldest such customer, or None."""
    n, p, e = (
        norm_name(data["name"]),
        norm_phone(data["mobile"]),
        norm_email(data["email"]),
    )
    if not (n and p and e):
        return None
    return (
        Customer.objects.annotate(
            n_name=Lower(_regexp_replace(Trim("name"), r"\s+", " ")),
            n_phone=Right(_regexp_replace("phone", r"\D", ""), 10),
            n_email=Lower(Trim("email")),
        )
        .filter(n_name=n, n_phone=p, n_email=e)
        .order_by("created_at")
        .first()
    )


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
    return bool(changed)


def _apply_purchase_address(customer, data):
    """Purchase inquiries: fill address1 / address2 / state / country on the
    customer ONLY where empty (same policy as above). Fields the Customer model
    does not have are skipped; the full address is always in the inquiry notes."""
    if data["type"] not in PURCHASE_TYPES:
        return
    wanted = {
        "address1": data["add1"],
        "address2": data["add2"],
        "state": data["state"],
        "country": data["country"],
    }
    changed = []
    for field, value in wanted.items():
        try:
            customer._meta.get_field(field)
        except FieldDoesNotExist:
            continue
        if value and not getattr(customer, field, None):
            setattr(customer, field, value)
            changed.append(field)
    if changed:
        customer.save(update_fields=changed + ["updated_at"])
    return bool(changed)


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
    label = REQUEST_TYPES[data["type"]]
    metadata_extra = {}
    if data["type"] in PURCHASE_TYPES:
        metadata_extra["isGift"] = data["isGift"]
        metadata_extra["formType"] = data["form_type"] or None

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
                    description=f"Inquiry created from website ({label})",
                    created_by=None,
                    metadata={
                        "code": inquiry.code,
                        "status": inquiry.status,
                        "source": inquiry.source,
                        "websiteType": data["type"],
                        "productName": data["for_product"] or None,
                        "productUrl": data["for_product_link"] or None,
                        "customerCreated": customer_created,
                        "websiteRef": data["website_ref"] or None,
                        **metadata_extra,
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
    Types: req_price, req_more_info, req_call_back, req_similar_products,
    product_purchase.
    """

    authentication_classes = [WebsiteAPIKeyAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [WebsiteInquiryThrottle]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def post(self, request):
        serializer = WebsiteInquirySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)  # Rules 3-4 -> 400
        data = serializer.validated_data

        # Name, phone and email all match -> the same customer, merged by the BE.
        # Otherwise a NEW customer record is created and existing customers are
        # never touched; the user decides in Merge / Keep separate.
        customer = _find_exact_customer(data)
        auto_merged = customer is not None
        if auto_merged:
            customer_created = False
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

        if auto_merged:
            # The merge: fill blank fields of the matched customer, with an audit entry
            note = f"Merged from {inquiry.code}"
            with audit_note(note):
                changed = _fill_empty_fields(customer, data)
                changed = _apply_purchase_address(customer, data) or changed
            if not changed:
                record_note(customer, note)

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
