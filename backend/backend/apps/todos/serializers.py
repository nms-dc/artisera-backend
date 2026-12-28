from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound

from gallery.models import Order
from inquiries.models import Inquiry, Sale
from .models import Reminder
from .services import is_rm

LINK_MODELS = {"inquiry": Inquiry, "sale": Sale, "order": Order}


class ReminderWriteSerializer(serializers.Serializer):
    """POST / PATCH body:
    {"title","dueDate","dueTime","priority","note","linkType","linkId"}
    (a nested "link": {"type","id"} is also accepted)."""

    title = serializers.CharField(max_length=200)
    dueDate = serializers.DateField()
    dueTime = serializers.TimeField(
        required=False, allow_null=True, input_formats=["%H:%M", "%H:%M:%S"]
    )
    priority = serializers.ChoiceField(choices=Reminder.PRIORITIES, required=False)
    note = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=1000
    )
    done = serializers.BooleanField(required=False)  # PATCH only; ignored on POST

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("This field may not be blank.")
        return value

    def validate_dueDate(self, value):
        today = timezone.localdate()
        if value >= today:
            return value
        # A past date is allowed on an edit when the date is unchanged
        # or the reminder is already overdue.
        reminder = self.context.get("reminder")
        if reminder is not None and (
            value == reminder.due_date or reminder.due_date < today
        ):
            return value
        raise serializers.ValidationError("Due date cannot be in the past.")

    def _link_from_request(self):
        """-> (present, linkType, linkId)"""
        data = self.initial_data
        if "link" in data and isinstance(data.get("link"), dict):
            return True, data["link"].get("type"), data["link"].get("id")
        if "link" in data and data.get("link") in (None, ""):
            return True, None, None
        if "linkType" in data or "linkId" in data:
            return True, data.get("linkType") or None, data.get("linkId") or None
        return False, None, None

    def validate(self, attrs):
        out = {}
        if "title" in attrs:
            out["title"] = attrs["title"]
        if "dueDate" in attrs:
            out["due_date"] = attrs["dueDate"]
        if "dueTime" in attrs:
            out["due_time"] = attrs["dueTime"]
        if "priority" in attrs:
            out["priority"] = attrs["priority"]
        if "note" in attrs:
            out["note"] = attrs["note"] or ""
        if "done" in attrs:
            out["done"] = attrs["done"]

        present, link_type, link_id = self._link_from_request()
        if present:
            if bool(link_type) != bool(link_id):  # both set, or both null
                raise serializers.ValidationError(
                    {
                        "linkType": [
                            "linkType and linkId must both be set or both be null."
                        ],
                        "linkId": [
                            "linkType and linkId must both be set or both be null."
                        ],
                    }
                )
            if not link_type:  # both null: clears the link
                out["link_type"], out["link_id"] = "", None
            else:
                model = LINK_MODELS.get(link_type)
                if model is None:
                    raise serializers.ValidationError(
                        {"linkType": ["Must be one of: inquiry, sale, order."]}
                    )
                try:
                    pk = serializers.UUIDField().to_internal_value(link_id)
                except serializers.ValidationError:
                    raise NotFound("Linked record not found.")
                qs = model.objects.filter(pk=pk)
                user = self.context["request"].user
                if link_type == "inquiry" and is_rm(user):
                    qs = qs.filter(rm=user)  # an RM can link only own inquiries
                if not qs.exists():
                    raise NotFound("Linked record not found.")  # 404
                out["link_type"], out["link_id"] = link_type, pk
        return out
