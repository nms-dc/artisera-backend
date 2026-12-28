from django.urls import path

from .views import CustomerHistoryChangesView, CustomerHistoryView

urlpatterns = [
    path("crm/customers/<uuid:customer_id>/history/", CustomerHistoryView.as_view()),
    path(
        "crm/customers/<uuid:customer_id>/history/changes/",
        CustomerHistoryChangesView.as_view(),
    ),
]
