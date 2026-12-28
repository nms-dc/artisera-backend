from django.urls import path

from .views import CustomerHistoryView

urlpatterns = [
    path("<uuid:customer_id>/history/", CustomerHistoryView.as_view()),
]
