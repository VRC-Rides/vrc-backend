from rest_framework.viewsets import ModelViewSet

from vrcrides.permissions import IsAdminOnly
from .models import AnalyticsSnapshot, AuditLog
from .serializers import AnalyticsSnapshotSerializer, AuditLogSerializer


class AnalyticsSnapshotViewSet(ModelViewSet):
    queryset = AnalyticsSnapshot.objects.all().order_by('-id')
    serializer_class = AnalyticsSnapshotSerializer
    permission_classes = [IsAdminOnly]


class AuditLogViewSet(ModelViewSet):
    queryset = AuditLog.objects.select_related('actor').all().order_by('-id')
    serializer_class = AuditLogSerializer
    permission_classes = [IsAdminOnly]
