from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import mixins
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet

from bookings.services import BookingError, role_for
from vrcrides.access import is_admin, org_ids_for
from vrcrides.storage import private_file_response

from .models import DamageClaim, DamageClaimPhoto, Review, TripPhoto
from .serializers import DamageClaimSerializer, DamageDecisionSerializer, ReviewSerializer
from .services import decide_damage_claim


class DamageClaimViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    """Both parties see claims on their bookings; admins decide."""

    serializer_class = DamageClaimSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = DamageClaim.objects.select_related('booking').prefetch_related('photos').order_by('-id')
        if is_admin(user):
            status_filter = self.request.query_params.get('status')
            return queryset.filter(status=status_filter) if status_filter else queryset
        return queryset.filter(Q(booking__user=user) | Q(booking__vehicle__organization_id__in=org_ids_for(user)))

    @action(detail=True, methods=['post'])
    def decide(self, request, pk=None):
        if not is_admin(request.user):
            raise PermissionDenied()
        claim = self.get_object()
        data = DamageDecisionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            claim = decide_damage_claim(
                claim=claim, admin=request.user, approve=data.validated_data['approve'],
                capture_amount=data.validated_data.get('capture_amount') or 0,
                note=data.validated_data.get('note', ''),
            )
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(self.get_serializer(claim).data)


class ReviewViewSet(mixins.ListModelMixin, GenericViewSet):
    """Public reviews of a member: `?user=<id>` (reviews they received) or `?vehicle=<id>`."""

    serializer_class = ReviewSerializer
    permission_classes = [AllowAny]

    def get_queryset(self):
        queryset = Review.objects.select_related('author', 'booking__vehicle').filter(is_hidden=False)
        params = self.request.query_params
        if params.get('user'):
            return queryset.filter(subject_id=params['user'])
        if params.get('vehicle'):
            return queryset.filter(booking__vehicle_id=params['vehicle'], direction=Review.Direction.RENTER_TO_OWNER)
        if is_admin(self.request.user):
            return Review.objects.select_related('author', 'booking__vehicle').all()
        return queryset.none()

    @action(detail=True, methods=['post'], permission_classes=[IsAuthenticated])
    def hide(self, request, pk=None):
        if not is_admin(request.user):
            raise PermissionDenied()
        review = get_object_or_404(Review, pk=pk)
        review.is_hidden = bool(request.data.get('hidden', True))
        review.save(update_fields=['is_hidden'])
        return Response({'id': review.id, 'is_hidden': review.is_hidden})


class TripPhotoView(APIView):
    """Private download of a check-in/out or damage-claim photo for the two parties and admins."""

    permission_classes = [IsAuthenticated]

    def get(self, request, kind, pk):
        if kind == 'check':
            photo = get_object_or_404(TripPhoto.objects.select_related('check_record__booking__vehicle'), pk=pk)
            booking = photo.check_record.booking
        elif kind == 'claim':
            photo = get_object_or_404(DamageClaimPhoto.objects.select_related('claim__booking__vehicle'), pk=pk)
            booking = photo.claim.booking
        else:
            raise ValidationError('Unknown photo type.')
        if role_for(request.user, booking) is None:
            # Same answer as "not found": do not reveal which ids exist.
            from django.http import Http404

            raise Http404
        return private_file_response(photo.image)
