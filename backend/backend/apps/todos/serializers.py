from rest_framework import serializers

from inquiries.models import Inquiry, Sale
from gallery.models import Order
from .models import Reminder
from .services import is_rm

LINK_MODELS = {"inquiry": Inquiry, "sale": Sale, "order": Order}


class ReminderWriteSerializer(serializers.Serializer):
    """POST / PATCH body. link: {"type": "inquiry|sale|order", "id": "<uuid>"} or null.
    (flat linkType / linkId also accepted)."""

    title = serializers.CharField(max_length=200)
    dueDate = serializers.DateField()
    dueTime = serializers.TimeField(
        required=False, allow_null=True, input_formats=["%H:%M", "%H:%M:%S"]
    )
    priority = serializers.ChoiceField(choices=Reminder.PRIORITIES, required=False)
    note = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=1000
    )
    done = serializers.BooleanField(required=False)

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Title is required.")
        return value

    def _link_from_request(self):
        data = self.initial_data
        if "link" in data:
            link = data.get("link")
            if link in (None, ""):
                return True, ("", None)
            if not isinstance(link, dict):
                raise serializers.ValidationError(
                    {"link": ["Must be an object or null."]}
                )
            return True, (link.get("type"), link.get("id"))
        if "linkType" in data or "linkId" in data:
            return True, (data.get("linkType"), data.get("linkId"))
        return False, None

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

        present, link = self._link_from_request()
        if present:
            link_type, link_id = link
            if not link_type and not link_id:
                out["link_type"], out["link_id"] = "", None
            else:
                model = LINK_MODELS.get(link_type)
                if model is None:
                    raise serializers.ValidationError(
                        {"link": ["type must be inquiry, sale or order."]}
                    )
                try:
                    link_id = serializers.UUIDField().to_internal_value(link_id)
                except serializers.ValidationError:
                    raise serializers.ValidationError({"link": ["id is not valid."]})
                qs = model.objects.filter(pk=link_id)
                if link_type == "inquiry" and is_rm(self.context["request"].user):
                    qs = qs.filter(rm=self.context["request"].user)  # RM: own inquiries
                if not qs.exists():
                    raise serializers.ValidationError(
                        {"link": ["Linked record not found."]}
                    )
                out["link_type"], out["link_id"] = link_type, link_id
        return out
