from django.urls import path

from .views import ReminderCreateView, ReminderDetailView, TodoListView

urlpatterns = [
    path("todos/", TodoListView.as_view()),
    path("reminders/", ReminderCreateView.as_view()),
    path("reminders/<str:reminder_id>/", ReminderDetailView.as_view()),
]
