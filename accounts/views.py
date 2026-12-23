from rest_framework.viewsets import ModelViewSet

from vrcrides.access import is_admin

from .models import User
from .permissions import IsAdminOrSelfForUserViewSet
from .serializers import UserSerializer


class UserViewSet(ModelViewSet):
    queryset = User.objects.none()
    serializer_class = UserSerializer
    permission_classes = [IsAdminOrSelfForUserViewSet]

    def get_queryset(self):
        user = self.request.user
        queryset = User.objects.all().order_by('-created_at')
        if is_admin(user):
            return queryset
        return queryset.filter(id=user.id)
