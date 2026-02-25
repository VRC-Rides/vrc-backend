from rest_framework.viewsets import ModelViewSet

from vrcrides.permissions import IsAdminOnly
from .models import NotificationTask
from .serializers import NotificationTaskSerializer


class NotificationTaskViewSet(ModelViewSet):
    queryset = NotificationTask.objects.select_related('user').all().order_by('-id')
    serializer_class = NotificationTaskSerializer
    permission_classes = [IsAdminOnly]
