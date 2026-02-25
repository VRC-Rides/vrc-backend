from rest_framework.viewsets import ModelViewSet

from .models import AnalyticsSnapshot, AuditLog
from .serializers import AnalyticsSnapshotSerializer, AuditLogSerializer


class AnalyticsSnapshotViewSet(ModelViewSet):
    queryset = AnalyticsSnapshot.objects.all().order_by('-id')
    serializer_class = AnalyticsSnapshotSerializer


class AuditLogViewSet(ModelViewSet):
    queryset = AuditLog.objects.select_related('actor').all().order_by('-id')
    serializer_class = AuditLogSerializer
