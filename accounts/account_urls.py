from django.urls import path

from .account_views import DeleteAccountView, DeletionCheckView, ExportDataView

urlpatterns = [
    path('deletion-check/', DeletionCheckView.as_view(), name='account_deletion_check'),
    path('delete/', DeleteAccountView.as_view(), name='account_delete'),
    path('export/', ExportDataView.as_view(), name='account_export'),
]
