from rest_framework.viewsets import ModelViewSet

from .models import NotificationTask
from .serializers import NotificationTaskSerializer


class NotificationTaskViewSet(ModelViewSet):
    queryset = NotificationTask.objects.select_related('user').all().order_by('-id')
    serializer_class = NotificationTaskSerializer
