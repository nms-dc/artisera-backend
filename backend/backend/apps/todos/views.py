from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Reminder
from .serializers import ReminderWriteSerializer
from .services import reminder_item, reminders_for, system_items


class TodoListView(APIView):
    """GET /crm/todos/ : system items for the user's role + the user's own reminders."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            {"results": system_items(request.user) + reminders_for(request.user)}
        )


def _own_reminder(request, reminder_id):
    raw = str(reminder_id)
    raw = raw[3:] if raw.startswith("td-") else raw
    if not raw.isdigit():
        raise NotFound("Reminder not found.")
    reminder = Reminder.objects.filter(pk=int(raw), owner=request.user).first()
    if reminder is None:  # other users' reminders look missing
        raise NotFound("Reminder not found.")
    return reminder


def _apply_done(reminder, values):
    if "done" in values:
        if values["done"] and not reminder.done:
            reminder.done_at = timezone.now()
        elif not values["done"]:
            reminder.done_at = None


class ReminderCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = ReminderWriteSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        values.pop("done", None)  # the server always starts with done=False
        reminder = Reminder.objects.create(owner=request.user, done=False, **values)
        return Response(reminder_item(reminder), status=status.HTTP_201_CREATED)


class ReminderDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, reminder_id):
        reminder = _own_reminder(request, reminder_id)
        serializer = ReminderWriteSerializer(
            data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        for field, value in values.items():
            setattr(reminder, field, value)
        _apply_done(reminder, values)
        reminder.save()
        return Response(reminder_item(reminder))

    def delete(self, request, reminder_id):
        _own_reminder(request, reminder_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
