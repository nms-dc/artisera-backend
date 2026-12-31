from rest_framework import serializers
from django.utils import timezone
from datetime import timedelta
from accounts.models import User, RM_ROLE_ID
from .models import (
    Artist,
    Category,
    Customer,
    Inquiry,
    Subcategory,
    InquiryActivity,
    Sale,
    Customer,
)
from decimal import Decimal
from django.db.models import Q, Sum
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Count, Q, Sum
import re

# Stored action -> value shown in the API. Anything not listed is returned as stored.
ACTIVITY_KIND_DISPLAY = {
    "touchbase": "Touchbase",
    "created": "Created",
}

_TOUCHBASE_REMARK_SEP = " | Remark: "

CUSTOMER_PROSPECT = "Prospect"
CUSTOMER_REPEAT_PROSPECT = "Repeat Prospect"
CUSTOMER_CLIENT = "Client"
CUSTOMER_REPEAT_CLIENT = "Repeat Client"


def derive_customer_type(total_inquiries, won_inquiries):
    """
    0 won, 0-1 inquiry : Prospect
    0 won, 2+ inquiries: Repeat Prospect
    1 won              : Client
    2+ won             : Repeat Client
    """
    if won_inquiries >= 2:
        return CUSTOMER_REPEAT_CLIENT
    if won_inquiries == 1:
        return CUSTOMER_CLIENT
    if total_inquiries >= 2:
        return CUSTOMER_REPEAT_PROSPECT
    return CUSTOMER_PROSPECT


def customer_inquiry_counts(customer_id):
    """(total, won) inquiry counts for one customer in a single query."""
    row = Inquiry.objects.filter(customer_id=customer_id).aggregate(
        total=Count("id"),
        won=Count("id", filter=Q(status=Inquiry.Status.WON)),
    )
    return row["total"], row["won"]


class InquiryListSerializer(serializers.ModelSerializer):

    customer = serializers.SerializerMethodField()
    category = serializers.SerializerMethodField()
    subcategory = serializers.SerializerMethodField()
    artist = serializers.SerializerMethodField()
    rm = serializers.SerializerMethodField()
    repeatProspect = serializers.SerializerMethodField()
    sale = serializers.SerializerMethodField()
    match = serializers.SerializerMethodField()

    value = serializers.DecimalField(
        max_digits=14,
        decimal_places=2,
        coerce_to_string=False,
        read_only=True,
    )

    inquiryType = serializers.CharField(source="inquiry_type", read_only=True)
    assignedOn = serializers.DateTimeField(
        source="assigned_on", read_only=True, allow_null=True
    )
    nextFollowUp = serializers.DateTimeField(
        source="next_follow_up", read_only=True, allow_null=True
    )
    nextAction = serializers.CharField(
        source="next_action", read_only=True, allow_null=True
    )
    lastContact = serializers.DateTimeField(
        source="last_contact", read_only=True, allow_null=True
    )
    closedAt = serializers.DateTimeField(
        source="closed_at", read_only=True, allow_null=True
    )
    expectedTimeline = serializers.CharField(
        source="expected_timeline", read_only=True, allow_null=True
    )
    budgetRange = serializers.CharField(
        source="budget_range", read_only=True, allow_null=True
    )
    artStyle = serializers.CharField(
        source="art_style", read_only=True, allow_null=True
    )
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)
    updatedAt = serializers.DateTimeField(source="updated_at", read_only=True)

    class Meta:
        model = Inquiry
        fields = [
            "match",
            "id",
            "code",
            "customer",
            "inquiryType",
            "requirement",
            "quantity",
            "value",
            "category",
            "subcategory",
            "artist",
            "source",
            "priority",
            "status",
            "rm",
            "assignedOn",
            "nextFollowUp",
            "nextAction",
            "lastContact",
            "closedAt",
            "notes",
            "expectedTimeline",
            "budgetRange",
            "artStyle",
            "repeatProspect",
            "sale",
            "createdAt",
            "updatedAt",
        ]

    @staticmethod
    def _ref(obj):
        return {"id": str(obj.id), "name": obj.name} if obj else None

    def _customer_type(self, obj):
        # One aggregate query per distinct customer, cached for the whole list.
        cache = self.__dict__.setdefault("_customer_counts_cache", {})
        if obj.customer_id not in cache:
            cache[obj.customer_id] = customer_inquiry_counts(obj.customer_id)
        total, won = cache[obj.customer_id]
        return derive_customer_type(total, won)

    def get_customer(self, obj):
        c = obj.customer
        if not c:
            return None
        return {
            "id": str(c.id),
            "code": c.code,
            "clientNumber": getattr(c, "client_number", None) or None,
            "name": c.name,
            "customerType": self._customer_type(obj),
            "phone": c.phone,
            "email": c.email,
            "location": c.location,
            "state": c.state,
            "address1": c.address1,
            "address2": c.address2 or None,
            "pin": c.pin,
            "country": c.country,
        }

    def get_category(self, obj):
        return self._ref(obj.category)

    def get_subcategory(self, obj):
        return self._ref(obj.subcategory)

    def get_artist(self, obj):
        return self._ref(obj.artist)

    def get_rm(self, obj):
        return self._ref(obj.rm)

    def get_repeatProspect(self, obj):
        # Prefer the annotation set in the view (no extra query per row)
        annotated = getattr(obj, "repeat_prospect", None)
        if annotated is not None:
            return annotated
        return (
            Inquiry.objects.filter(customer_id=obj.customer_id)
            .exclude(pk=obj.pk)
            .exists()
        )

    def get_sale(self, obj):
        try:
            sale = obj.sale
        except ObjectDoesNotExist:
            return None

        # Imported here so inquiries doesn't depend on gallery at load time.
        from gallery.services import derive_status

        dt = serializers.DateTimeField()

        def _dt(value):
            return dt.to_representation(value) if value else None

        products = list(sale.products.all())
        orders = list(sale.orders.all())  # reverse relation from gallery.Order

        total_products = sum(p.quantity for p in products)
        ordered_ids = {
            op.sale_product_id for o in orders for op in o.order_products.all()
        }
        remaining = sum(p.quantity for p in products if p.id not in ordered_ids)

        try:
            email = sale.email_status
        except ObjectDoesNotExist:
            email = None

        if email and email.received_at:
            email_status = "Received"
        elif email and email.rm_email_sent_at:
            email_status = "Sent"
        else:
            email_status = "Pending"

        return {
            "id": str(sale.id),
            "saleNumber": sale.code,
            "saleDate": _dt(sale.sale_date),
            "totalValue": float(sale.total_value),
            "paymentStatus": sale.payment_status,
            "totalProducts": total_products,
            "productsRemaining": remaining,
            "totalOrders": len(orders),
            "orders": [
                {
                    "id": str(o.id),
                    "orderNumber": o.order_number,
                    "status": derive_status(o),
                }
                for o in orders
            ],
            "emailStatus": email_status,
            "emailSentAt": _dt(email.rm_email_sent_at) if email else None,
        }

    def get_match(self, obj):
        # filled by InquiryListView for the current page; null everywhere else
        return (self.context.get("matches") or {}).get(obj.pk)


class InquiryCreateSerializer(serializers.Serializer):
    customerId = serializers.UUIDField()
    inquiryType = serializers.ChoiceField(choices=Inquiry.InquiryType.choices)
    source = serializers.ChoiceField(choices=Inquiry.Source.choices)
    requirement = serializers.CharField(max_length=500)
    quantity = serializers.IntegerField(min_value=1)
    value = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )
    categoryId = serializers.UUIDField(required=False, allow_null=True)
    subcategoryId = serializers.UUIDField(required=False, allow_null=True)
    artistId = serializers.UUIDField(required=False, allow_null=True)
    rmId = serializers.UUIDField(required=False, allow_null=True)
    priority = serializers.ChoiceField(
        choices=Inquiry.Priority.choices,
        required=False,
    )
    notes = serializers.CharField(
        max_length=1000,
        required=False,
        allow_blank=True,
    )
    expectedTimeline = serializers.CharField(
        required=False,
        allow_blank=True,
    )
    budgetRange = serializers.CharField(
        required=False,
        allow_blank=True,
    )
    artStyle = serializers.CharField(
        required=False,
        allow_blank=True,
    )

    def validate_customerId(self, value):
        if not Customer.objects.filter(id=value).exists():
            raise serializers.ValidationError("Customer does not exist.")
        return value

    def validate_categoryId(self, value):
        if value and not Category.objects.filter(id=value).exists():
            raise serializers.ValidationError("Category does not exist.")
        return value

    def validate_subcategoryId(self, value):
        if value and not Subcategory.objects.filter(id=value).exists():
            raise serializers.ValidationError("Subcategory does not exist.")
        return value

    def validate_artistId(self, value):
        if value and not Artist.objects.filter(id=value).exists():
            raise serializers.ValidationError("Artist does not exist.")
        return value

    def validate_rmId(self, value):
        if (
            value
            and not User.objects.filter(
                id=value,
                is_active=True,
                role_id="RM",
            ).exists()
        ):
            raise serializers.ValidationError("Active RM does not exist.")
        return value

    def validate(self, attrs):
        category_id = attrs.get("categoryId")
        subcategory_id = attrs.get("subcategoryId")

        # On PATCH, fall back to the existing inquiry's values
        instance = self.context.get("instance")
        if instance is not None:
            if "categoryId" not in attrs:
                category_id = instance.category_id
            if "subcategoryId" not in attrs:
                subcategory_id = instance.subcategory_id

        # A subcategory only makes sense inside a category.
        if subcategory_id and not category_id:
            raise serializers.ValidationError(
                {"categoryId": ["Select a category for the subcategory."]}
            )

        if category_id and subcategory_id:
            if not Subcategory.objects.filter(
                id=subcategory_id, category_id=category_id
            ).exists():
                raise serializers.ValidationError(
                    {
                        "subcategoryId": [
                            "Subcategory does not belong to the selected category."
                        ]
                    }
                )
        return attrs


class InquiryAssignSerializer(serializers.Serializer):
    rmId = serializers.UUIDField()
    priority = serializers.ChoiceField(
        choices=Inquiry.Priority.choices,
        required=False,
    )

    def validate_rmId(self, value):
        if not User.objects.filter(
            id=value, is_active=True, role_id=RM_ROLE_ID
        ).exists():
            raise serializers.ValidationError("Active RM does not exist.")
        return value


class InquiryBulkSerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=False,
        max_length=100,
    )
    action = serializers.ChoiceField(choices=["reassign"])
    rmId = serializers.UUIDField()

    def validate_ids(self, value):
        # Drop duplicates, keep order
        return list(dict.fromkeys(value))

    def validate_rmId(self, value):
        if not User.objects.filter(
            id=value, is_active=True, role_id=RM_ROLE_ID
        ).exists():
            raise serializers.ValidationError("Active RM does not exist.")
        return value


class InquiryStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Inquiry.Status.choices)
    remark = serializers.CharField(max_length=500, required=False, allow_blank=True)

    def validate(self, attrs):
        remark = (attrs.get("remark") or "").strip()
        if attrs["status"] == Inquiry.Status.LOST and not remark:
            raise serializers.ValidationError(
                {"remark": ["A remark is required when closing as Lost."]}
            )
        attrs["remark"] = remark
        return attrs


class InquiryActivitySerializer(serializers.ModelSerializer):
    inquiryId = serializers.SerializerMethodField()
    kind = serializers.SerializerMethodField()
    method = serializers.SerializerMethodField()
    text = serializers.CharField(source="description", read_only=True)
    notes = serializers.SerializerMethodField()
    remark = serializers.SerializerMethodField()
    nextFollowUp = serializers.SerializerMethodField()
    by = serializers.SerializerMethodField()
    at = serializers.DateTimeField(source="created_at", read_only=True)

    class Meta:
        model = InquiryActivity
        fields = [
            "id",
            "inquiryId",
            "kind",
            "method",
            "text",
            "notes",
            "remark",
            "nextFollowUp",
            "by",
            "at",
        ]

    @staticmethod
    def _touchbase_text_parts(obj):
        """
        (notes, remark) read from the description of a touchbase row, for rows
        saved before notes/remark were kept in metadata. Format:
        'Touchbase recorded via <method>[: <notes>][ | Remark: <remark>]'
        """
        if obj.action != "touchbase":
            return "", ""
        method = (obj.metadata or {}).get("method") or ""
        prefix = f"Touchbase recorded via {method}"
        text = obj.description or ""
        if not text.startswith(prefix):
            return "", ""

        rest = text[len(prefix) :]
        remark = ""
        if _TOUCHBASE_REMARK_SEP in rest:
            rest, remark = rest.split(_TOUCHBASE_REMARK_SEP, 1)
        notes = rest[2:] if rest.startswith(": ") else ""
        return notes.strip(), remark.strip()

    def get_inquiryId(self, obj):
        return str(obj.inquiry_id)

    def get_kind(self, obj):
        return ACTIVITY_KIND_DISPLAY.get(obj.action, obj.action)

    def get_method(self, obj):
        return (obj.metadata or {}).get("method")

    def get_notes(self, obj):
        value = (obj.metadata or {}).get("notes")
        if not value:
            value = self._touchbase_text_parts(obj)[0]
        return value or None

    def get_remark(self, obj):
        value = (obj.metadata or {}).get("remark")
        if not value:
            value = self._touchbase_text_parts(obj)[1]
        return value or None

    def get_nextFollowUp(self, obj):
        return (obj.metadata or {}).get("nextFollowUp")

    def get_by(self, obj):
        user = obj.created_by
        return {"id": str(user.id), "name": user.name} if user else None


class CustomerListSerializer(serializers.ModelSerializer):
    altPhone = serializers.SerializerMethodField()
    address2 = serializers.SerializerMethodField()
    notes = serializers.SerializerMethodField()
    clientNumber = serializers.SerializerMethodField()
    customerType = serializers.SerializerMethodField()
    customerSince = serializers.DateTimeField(
        source="customer_since", read_only=True, allow_null=True
    )
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)

    repeatProspect = serializers.SerializerMethodField()
    totalInquiries = serializers.SerializerMethodField()
    openInquiries = serializers.SerializerMethodField()
    wonInquiries = serializers.SerializerMethodField()
    totalValue = serializers.SerializerMethodField()
    lastActivityAt = serializers.SerializerMethodField()

    rm = serializers.SerializerMethodField()
    originalInquiry = serializers.SerializerMethodField()

    class Meta:
        model = Customer
        fields = [
            "id",
            "code",
            "clientNumber",
            "name",
            "phone",
            "email",
            "location",
            "state",
            "address1",
            "address2",
            "pin",
            "country",
            "altPhone",
            "customerType",
            "repeatProspect",
            "customerSince",
            "status",
            "source",
            "originalInquiry",
            "rm",
            "notes",
            "createdAt",
            "totalInquiries",
            "openInquiries",
            "wonInquiries",
            "totalValue",
            "ltv",
            "lastActivityAt",
        ]

    # --- nullable text fields: "" -> null, as in the FE sample ---
    def get_altPhone(self, obj):
        return obj.alt_phone or None

    def get_clientNumber(self, obj):
        return obj.client_number or None

    def get_address2(self, obj):
        return obj.address2 or None

    def get_notes(self, obj):
        return obj.notes or None

    def get_rm(self, obj):
        if not obj.rm:
            return None
        return {"id": str(obj.rm.id), "name": obj.rm.name}

    # --- counters: use annotations from the view, fall back to queries ---
    def _annotated(self, obj, attr, fallback):
        value = getattr(obj, attr, None)
        return value if value is not None else fallback()

    def get_totalInquiries(self, obj):
        return self._annotated(obj, "total_inquiries", lambda: obj.inquiries.count())

    def get_openInquiries(self, obj):
        return self._annotated(
            obj,
            "open_inquiries",
            lambda: obj.inquiries.exclude(
                status__in=[Inquiry.Status.WON, Inquiry.Status.LOST]
            ).count(),
        )

    def get_wonInquiries(self, obj):
        return self._annotated(
            obj,
            "won_inquiries",
            lambda: obj.inquiries.filter(status=Inquiry.Status.WON).count(),
        )

    def get_customerType(self, obj):
        return derive_customer_type(
            self.get_totalInquiries(obj), self.get_wonInquiries(obj)
        )

    def get_totalValue(self, obj):
        total = getattr(obj, "total_value", None)
        if total is None:
            total = obj.inquiries.aggregate(t=Sum("value"))["t"]
        return float(total or 0)

    def get_lastActivityAt(self, obj):
        value = getattr(obj, "last_activity_at", None)
        if value is None:
            last = obj.inquiries.order_by("-updated_at").first()
            value = last.updated_at if last else None
        return value

    def get_repeatProspect(self, obj):
        return self.get_totalInquiries(obj) > 1

    def get_originalInquiry(self, obj):
        first = getattr(obj, "first_inquiry", None)  # prefetched list, see view
        if first is not None:
            inquiry = first[0] if first else None
        else:
            inquiry = obj.inquiries.order_by("created_at").first()
        if not inquiry:
            return None
        return {"id": str(inquiry.id), "code": inquiry.code}


class CustomerCreateSerializer(serializers.ModelSerializer):
    customerType = serializers.CharField(
        source="customer_type", required=False, default="Prospect"
    )
    altPhone = serializers.CharField(
        source="alt_phone",
        required=False,
        allow_null=True,
        allow_blank=True,
        max_length=20,
    )
    rmId = serializers.UUIDField(required=False, allow_null=True)
    state = serializers.CharField(required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    ltv = serializers.IntegerField(required=False, allow_null=True, min_value=0)

    class Meta:
        model = Customer
        fields = [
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
            "customerType",
            "source",
            "rmId",
            "notes",
            "ltv",
        ]

    # ---- text fields: blank "" arrives from the FE and is accepted ----
    def validate_name(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        return value

    def validate_phone(self, value):
        value = (value or "").strip()
        if value and Customer.objects.filter(phone=value).exists():
            raise serializers.ValidationError(
                "A customer with this phone number already exists."
            )
        return value

    def validate_email(self, value):
        value = (value or "").strip().lower()
        if value and Customer.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                "A customer with this email already exists."
            )
        return value

    def validate_rmId(self, value):
        if (
            value
            and not User.objects.filter(
                id=value, is_active=True, role_id=RM_ROLE_ID
            ).exists()
        ):
            raise serializers.ValidationError("Active RM does not exist.")
        return value

    def validate(self, attrs):
        # PIN: 6 digits for India (or no country), anything for other countries
        country = (attrs.get("country") or "").strip() or "India"
        pin = (attrs.get("pin") or "").strip()
        if pin and country.lower() == "india" and not re.fullmatch(r"\d{6}", pin):
            raise serializers.ValidationError(
                {"pin": ["PIN must be 6 digits for India."]}
            )
        attrs["pin"] = pin
        attrs["country"] = country
        return attrs

    def create(self, validated_data):
        rm_id = validated_data.pop("rmId", None)

        # "" from the form means "not given"
        validated_data["alt_phone"] = (
            validated_data.get("alt_phone") or ""
        ).strip() or None
        validated_data["source"] = (
            validated_data.get("source") or ""
        ).strip() or "Direct"
        validated_data["notes"] = (validated_data.get("notes") or "").strip() or None

        last_customer = (
            Customer.objects.filter(code__startswith="CUST-").order_by("-code").first()
        )
        next_number = 1
        if last_customer:
            try:
                next_number = int(last_customer.code.split("-")[-1]) + 1
            except (ValueError, IndexError):
                pass

        return Customer.objects.create(
            code=f"CUST-{next_number:04d}",
            status="Active",
            rm_id=rm_id,
            **validated_data,
        )


class CustomerUpdateSerializer(serializers.ModelSerializer):
    customerType = serializers.CharField(source="customer_type", required=False)
    altPhone = serializers.CharField(
        source="alt_phone",
        required=False,
        allow_null=True,
        allow_blank=True,
        max_length=20,
    )
    rmId = serializers.UUIDField(source="rm_id", required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    ltv = serializers.IntegerField(required=False, allow_null=True, min_value=0)

    class Meta:
        model = Customer
        fields = [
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
            "customerType",
            "status",
            "source",
            "rmId",
            "notes",
            "ltv",
        ]

    def validate_name(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        return value

    def validate_email(self, value):
        value = (value or "").strip().lower()
        if not value:
            return value
        if (
            Customer.objects.filter(email__iexact=value)
            .exclude(pk=self.instance.pk)
            .exists()
        ):
            raise serializers.ValidationError(
                "A customer with this email already exists."
            )
        return value

    def validate_phone(self, value):
        value = (value or "").strip()
        if not value:
            return value
        if Customer.objects.filter(phone=value).exclude(pk=self.instance.pk).exists():
            raise serializers.ValidationError(
                "A customer with this phone number already exists."
            )
        return value

    def validate_altPhone(self, value):
        return (value or "").strip() or None  # "" clears it

    def validate_notes(self, value):
        return (value or "").strip() or None

    def validate_country(self, value):
        return (value or "").strip() or "India"

    def validate_rmId(self, value):
        if (
            value
            and not User.objects.filter(
                id=value, is_active=True, role_id=RM_ROLE_ID
            ).exists()
        ):
            raise serializers.ValidationError("Active RM does not exist.")
        return value  # null = no RM

    def validate(self, attrs):
        # PIN: 6 digits for India. Checked only when pin or country is being changed,
        # using the stored value for the one that is not sent.
        if "pin" in attrs or "country" in attrs:
            pin = (attrs["pin"] if "pin" in attrs else self.instance.pin or "").strip()
            country = (
                attrs["country"]
                if "country" in attrs
                else (self.instance.country or "India")
            )
            if pin and country.lower() == "india" and not re.fullmatch(r"\d{6}", pin):
                raise serializers.ValidationError(
                    {"pin": ["PIN must be 6 digits for India."]}
                )
            if "pin" in attrs:
                attrs["pin"] = pin
        return attrs


class CustomerActivitySerializer(serializers.ModelSerializer):
    inquiryId = serializers.UUIDField(
        source="inquiry_id",
        read_only=True,
    )

    kind = serializers.CharField(
        source="action",
        read_only=True,
    )

    text = serializers.CharField(
        source="description",
        read_only=True,
    )

    method = serializers.SerializerMethodField()
    nextFollowUp = serializers.SerializerMethodField()
    by = serializers.SerializerMethodField()

    at = serializers.DateTimeField(
        source="created_at",
        read_only=True,
    )

    class Meta:
        model = InquiryActivity
        fields = [
            "id",
            "inquiryId",
            "kind",
            "method",
            "text",
            "nextFollowUp",
            "by",
            "at",
        ]

    def get_method(self, obj):
        return obj.metadata.get("method")

    def get_nextFollowUp(self, obj):
        return obj.metadata.get("nextFollowUp")

    def get_by(self, obj):
        if not obj.created_by:
            return None

        return {
            "id": obj.created_by.id,
            "name": obj.created_by.name,
        }


class MasterOptionSerializer(serializers.ModelSerializer):
    categoryId = serializers.SerializerMethodField()

    class Meta:
        model = Category  # We will dynamically use this serializer
        fields = [
            "id",
            "name",
            "categoryId",
        ]

    def get_categoryId(self, obj):
        if hasattr(obj, "category_id"):
            return obj.category_id
        return None


class SaleProductInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255)
    artistId = serializers.UUIDField(required=False, allow_null=True)
    url = serializers.CharField(
        max_length=500, required=False, allow_null=True, allow_blank=True
    )
    listedPrice = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0")
    )
    quantity = serializers.IntegerField(min_value=1, default=1)
    productStatus = serializers.CharField(
        max_length=50, required=False, allow_blank=True
    )
    commissionReadyDate = serializers.DateTimeField(required=False, allow_null=True)
    orderNotes = serializers.CharField(required=False, allow_blank=True)

    def validate_artistId(self, value):
        if value and not Artist.objects.filter(id=value).exists():
            raise serializers.ValidationError("Artist does not exist.")
        return value


class InquiryWonSerializer(serializers.Serializer):
    totalValue = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.01")
    )
    saleDate = serializers.DateTimeField()
    certificatePlan = serializers.CharField(
        max_length=50, required=False, allow_blank=True
    )
    products = SaleProductInputSerializer(many=True, allow_empty=False)
    shipmentPriority = serializers.CharField(
        max_length=30, required=False, allow_blank=True, default="Normal"
    )
    requiredShipmentDate = serializers.DateTimeField(required=False, allow_null=True)
    shipmentInstructions = serializers.CharField(required=False, allow_blank=True)
    paymentStatus = serializers.CharField(
        max_length=30, required=False, allow_blank=True, default="Pending"
    )
    paymentNotes = serializers.CharField(required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True)


class CustomerSaleSerializer(serializers.ModelSerializer):
    saleNumber = serializers.CharField(source="code", read_only=True)
    saleDate = serializers.DateTimeField(source="sale_date", read_only=True)
    totalValue = serializers.DecimalField(
        source="total_value",
        max_digits=14,
        decimal_places=2,
        coerce_to_string=False,
        read_only=True,
    )
    paymentStatus = serializers.CharField(source="payment_status", read_only=True)
    totalOrders = serializers.SerializerMethodField()
    totalProducts = serializers.SerializerMethodField()
    productsRemaining = serializers.SerializerMethodField()
    orders = serializers.SerializerMethodField()
    emailStatus = serializers.SerializerMethodField()
    emailSentAt = serializers.SerializerMethodField()
    inquiry = serializers.SerializerMethodField()

    class Meta:
        model = Sale
        fields = [
            "id",
            "saleNumber",
            "saleDate",
            "totalValue",
            "paymentStatus",
            "totalOrders",
            "totalProducts",
            "productsRemaining",
            "orders",
            "emailStatus",
            "emailSentAt",
            "inquiry",
        ]

    def get_totalProducts(self, obj):
        return sum(p.quantity for p in obj.products.all())

    # Placeholders until Order / email models exist
    def get_orders(self, obj):
        return []

    def get_totalOrders(self, obj):
        return len(self.get_orders(obj))

    def get_productsRemaining(self, obj):
        return self.get_totalProducts(obj)

    def get_emailStatus(self, obj):
        return "Pending"

    def get_emailSentAt(self, obj):
        return None

    def get_inquiry(self, obj):
        return {"id": str(obj.inquiry_id), "code": obj.inquiry.code}


class InquiryAssignSerializer(serializers.Serializer):
    rmId = serializers.UUIDField()
    priority = serializers.ChoiceField(choices=Inquiry.Priority.choices)

    def validate_rmId(self, value):
        if not User.objects.filter(
            id=value, is_active=True, role_id=RM_ROLE_ID
        ).exists():
            raise serializers.ValidationError("Active RM does not exist.")
        return value


class InquiryTouchbaseSerializer(serializers.Serializer):
    method = serializers.CharField(max_length=50)
    at = serializers.DateTimeField(
        error_messages={
            "invalid": "Enter a valid date and time in ISO-8601 format, e.g. 2026-11-30T08:15:00Z.",
            "required": "The touchbase date and time is required.",
            "null": "The touchbase date and time is required.",
        }
    )
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    remark = serializers.CharField(max_length=1000, required=False, allow_blank=True)

    def validate_at(self, value):
        now = timezone.now()
        # Allow up to 5 minutes of difference between the browser and server clocks.
        if value > now + timedelta(minutes=5):
            raise serializers.ValidationError(
                "The touchbase date and time cannot be in the future. "
                f"Send it in UTC (ISO-8601 with Z). Server time is "
                f"{now.strftime('%Y-%m-%dT%H:%M:%SZ')}."
            )
        return value


_PARKED_OR_CLOSED = (
    Inquiry.Status.NURTURE.value,
    Inquiry.Status.WON.value,
    Inquiry.Status.LOST.value,
)


class InquiryInteractionSerializer(serializers.Serializer):
    method = serializers.CharField(max_length=50)
    at = serializers.DateTimeField()
    nextFollowUp = serializers.DateTimeField(required=False, allow_null=True)
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    moveTo = serializers.ChoiceField(
        choices=[
            Inquiry.Status.ACTIVE_CONVERSATIONS.value,
            *_PARKED_OR_CLOSED,
        ],
        required=False,
    )

    def validate_at(self, value):
        if value > timezone.now():
            raise serializers.ValidationError(
                "The date and time cannot be in the future."
            )
        return value

    def validate(self, attrs):
        if attrs.get("moveTo") in _PARKED_OR_CLOSED:
            attrs["nextFollowUp"] = None  # omitted by design for Nurture/Won/Lost
            return attrs

        value = attrs.get("nextFollowUp")
        if value is None:
            raise serializers.ValidationError(
                {"nextFollowUp": ["This field is required."]}
            )
        if value <= timezone.now():
            raise serializers.ValidationError(
                {"nextFollowUp": ["This must be a future date and time."]}
            )
        return attrs


class InquirySnoozeSerializer(serializers.Serializer):
    nextFollowUp = serializers.DateTimeField(
        error_messages={
            "invalid": "Enter a valid date and time in ISO-8601 format, e.g. 2026-12-05T10:00:00Z.",
            "required": "The new follow-up date and time is required.",
            "null": "The new follow-up date and time is required.",
        }
    )
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    remark = serializers.CharField(max_length=1000, required=False, allow_blank=True)

    def validate_nextFollowUp(self, value):
        if value <= timezone.now():
            raise serializers.ValidationError(
                "The follow-up date and time must be in the future."
            )
        return value


class InquiryStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=[
            Inquiry.Status.WON.value,
            Inquiry.Status.LOST.value,
            Inquiry.Status.NURTURE.value,
            Inquiry.Status.ACTIVE_CONVERSATIONS.value,
        ]
    )
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True)
    nextFollowUp = serializers.DateTimeField(required=False, allow_null=True)

    def validate_nextFollowUp(self, value):
        if value and value <= timezone.now():
            raise serializers.ValidationError("Choose a date in the future.")
        return value


class ArtistCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)

    categoryId = serializers.UUIDField(required=False, allow_null=True)

    subcategoryId = serializers.UUIDField(required=False, allow_null=True)

    nationality = serializers.CharField(
        max_length=100, required=False, allow_blank=True
    )

    def validate_name(self, value):
        value = value.strip()

        if not value:
            raise serializers.ValidationError("This field may not be blank.")

        queryset = Artist.objects.filter(name__iexact=value)

        # Exclude the current artist during updates.
        if self.instance:
            queryset = queryset.exclude(id=self.instance.id)

        if queryset.exists():
            raise serializers.ValidationError(
                "An artist with this name already exists."
            )

        return value

    def validate_categoryId(self, value):
        if value and not Category.objects.filter(id=value, is_active=True).exists():
            raise serializers.ValidationError("Category does not exist.")

        return value

    def validate_subcategoryId(self, value):
        if value and not Subcategory.objects.filter(id=value, is_active=True).exists():
            raise serializers.ValidationError("Subcategory does not exist.")

        return value

    def validate(self, attrs):
        category_id = attrs.get(
            "categoryId", self.instance.category_id if self.instance else None
        )

        subcategory_id = attrs.get(
            "subcategoryId", self.instance.subcategory_id if self.instance else None
        )

        if subcategory_id:
            subcategory = Subcategory.objects.filter(
                id=subcategory_id, is_active=True
            ).first()

            if not category_id:
                raise serializers.ValidationError(
                    {"subcategoryId": "Please select a category."}
                )

            if str(subcategory.category_id) != str(category_id):
                raise serializers.ValidationError(
                    {
                        "subcategoryId": (
                            "Selected subcategory does not belong "
                            "to the selected category."
                        )
                    }
                )

        return attrs
