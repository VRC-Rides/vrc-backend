from rest_framework.viewsets import ModelViewSet

from accounts.models import User
from vrcrides.permissions import IsAdminOrHostStaffReadOnly
from .models import Booking
from .serializers import BookingSerializer


class BookingViewSet(ModelViewSet):
    queryset = Booking.objects.none()
    serializer_class = BookingSerializer
    permission_classes = [IsAdminOrHostStaffReadOnly]

    def get_queryset(self):
        queryset = Booking.objects.select_related(
            'user',
            'package',
            'vehicle',
            'vehicle__organization',
        ).all().order_by('-id')

        user = self.request.user
        if not user.is_authenticated:
            return Booking.objects.none()

        if user.is_superuser or user.role == User.Role.ADMIN:
            return queryset

        if user.role == User.Role.CUSTOMER:
            return queryset.filter(user=user)

        if user.role == User.Role.HOST_STAFF:
            return queryset.filter(
                vehicle__organization__members__user=user
            ).distinct()

        return Booking.objects.none()
