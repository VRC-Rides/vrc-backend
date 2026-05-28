from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from assets.models import Package
from vrcrides.permissions import IsAdminOrCustomerCreateHostStaffReadOnly
from .models import Booking
from .pricing import compute_quote, compute_total_amount
from .serializers import BookingSerializer


class BookingViewSet(ModelViewSet):
    queryset = Booking.objects.none()
    serializer_class = BookingSerializer
    permission_classes = [IsAdminOrCustomerCreateHostStaffReadOnly]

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

    def perform_create(self, serializer):
        user = self.request.user

        vehicle = serializer.validated_data.get('vehicle')
        package = serializer.validated_data.get('package')
        if vehicle is None or package is None:
            raise ValidationError('Vehicle and package are required.')

        if not vehicle.is_active:
            raise ValidationError('Selected vehicle is not available.')
        if not package.is_active:
            raise ValidationError('Selected package is not available.')

        start_at = serializer.validated_data.get('start_at')
        end_at = serializer.validated_data.get('end_at')
        if not start_at or not end_at or start_at >= end_at:
            raise ValidationError('Booking start/end time is invalid.')

        is_admin = user.is_superuser or user.role == User.Role.ADMIN
        if not is_admin and user.role != User.Role.CUSTOMER:
            raise PermissionDenied('Only customers can create bookings.')

        # Server-authoritative pricing — ignore any total_amount sent by the client.
        total_amount = compute_total_amount(package=package, start_at=start_at, end_at=end_at)

        # Atomic conflict check: lock the vehicle row and re-check for overlapping
        # active bookings before insert. Without this, two concurrent customers can
        # both pass an availability check and both create bookings for the same range.
        with transaction.atomic():
            from assets.models import Vehicle  # local import to avoid cycle
            Vehicle.objects.select_for_update().filter(pk=vehicle.pk).first()

            conflict = Booking.objects.filter(
                vehicle=vehicle,
                status__in=[Booking.Status.CREATED, Booking.Status.CONFIRMED],
                start_at__lt=end_at,
                end_at__gt=start_at,
            ).exists()
            if conflict:
                raise ValidationError(
                    'This vehicle is already booked for the requested dates.'
                )

            save_kwargs = {'total_amount': total_amount}
            if is_admin:
                save_kwargs['user'] = serializer.validated_data.get('user', user)
            else:
                save_kwargs['user'] = user
            booking = serializer.save(**save_kwargs)

        # Best-effort confirmation email (outside the lock).
        from notifications.services import notify
        notify(
            user=booking.user,
            event='booking_created',
            context={
                'booking_id': booking.id,
                'vehicle_name': getattr(booking.vehicle, 'name', ''),
                'start_date': booking.start_at.date().isoformat(),
                'end_date': booking.end_at.date().isoformat(),
                'total_amount': str(booking.total_amount),
                'currency': 'USD',
            },
        )

    @action(detail=False, methods=['get'], permission_classes=[AllowAny])
    def quote(self, request):
        """
        Public pricing quote so the UI can show an authoritative breakdown
        before a booking is created. Query params: package, start_at, end_at.
        Returns the same numbers the server will charge.
        """
        package_id = request.query_params.get('package')
        start_raw = request.query_params.get('start_at')
        end_raw = request.query_params.get('end_at')
        if not (package_id and start_raw and end_raw):
            raise ValidationError('package, start_at and end_at are required.')

        package = get_object_or_404(Package, pk=package_id)
        start_at = parse_datetime(start_raw)
        end_at = parse_datetime(end_raw)
        if not start_at or not end_at:
            raise ValidationError('start_at and end_at must be ISO datetimes.')
        if start_at >= end_at:
            raise ValidationError('start_at must be before end_at.')

        quote = compute_quote(package=package, start_at=start_at, end_at=end_at)
        return Response(quote.as_dict(), status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        booking = self.get_object()
        user = request.user

        if not (user.is_superuser or user.role == User.Role.ADMIN or booking.user_id == user.id):
            raise PermissionDenied('You can only cancel your own booking.')

        if booking.status in {Booking.Status.CANCELLED, Booking.Status.COMPLETED}:
            raise ValidationError('This booking cannot be cancelled.')

        booking.status = Booking.Status.CANCELLED
        booking.save(update_fields=['status'])
        return Response({'ok': True, 'status': booking.status}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        booking = self.get_object()
        user = request.user

        if user.is_superuser or user.role == User.Role.ADMIN:
            pass
        elif user.role == User.Role.HOST_STAFF:
            organization = booking.vehicle.organization
            if organization is None:
                raise PermissionDenied('This booking is not associated with an organization.')
            is_member = organization.members.filter(user=user).exists()
            if not is_member:
                raise PermissionDenied('You are not allowed to confirm this booking.')
        else:
            raise PermissionDenied('You are not allowed to confirm this booking.')

        if booking.status != Booking.Status.CREATED:
            raise ValidationError('Only newly created bookings can be confirmed.')

        booking.status = Booking.Status.CONFIRMED
        booking.save(update_fields=['status'])
        return Response({'ok': True, 'status': booking.status}, status=status.HTTP_200_OK)
