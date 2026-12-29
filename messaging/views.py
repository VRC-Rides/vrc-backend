from accounts.verification import require_verified_email
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.viewsets import GenericViewSet

from bookings.models import Booking
from marketplace.models import SaleListing
from vrcrides.access import SUSPENDED_TEXT, is_admin, is_suspended

from . import services
from .models import Conversation, Report, UserBlock
from .serializers import ConversationSerializer, ConversationStartSerializer, MessageSerializer, ReportSerializer


class ConversationViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    """Inbox. POST {booking} or {sale_listing} (+ optional first `body`) opens or reuses the conversation."""

    serializer_class = ConversationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = Conversation.objects.select_related('booking__vehicle', 'sale_listing').prefetch_related(
            'participants')
        if is_admin(user) and self.action != 'list':
            return queryset
        return queryset.filter(participants=user)

    def get_serializer_context(self):
        return {**super().get_serializer_context(), 'viewer': self.request.user}

    def get_throttles(self):
        if self.request.method == 'POST' and self.action in ('create', 'messages'):
            self.throttle_scope = 'messages'
            return [*super().get_throttles(), ScopedRateThrottle()]
        return super().get_throttles()

    def create(self, request):
        require_verified_email(request.user)
        data = ConversationStartSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if request.user.is_guest and not data.validated_data.get('booking'):
            raise PermissionDenied('Create an account to message sellers.')
        if is_suspended(request.user) and not data.validated_data.get('booking'):
            raise PermissionDenied(SUSPENDED_TEXT)
        try:
            if data.validated_data.get('booking'):
                booking = get_object_or_404(Booking.objects.select_related('vehicle__organization'),
                                            pk=data.validated_data['booking'])
                conversation = services.conversation_for_booking(booking, request.user)
            else:
                listing = get_object_or_404(SaleListing.objects.select_related('organization'),
                                            pk=data.validated_data['sale_listing'])
                conversation = services.conversation_for_listing(listing, request.user)
            if data.validated_data.get('body'):
                services.send_message(conversation, request.user, data.validated_data['body'])
        except services.MessagingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(self.get_serializer(conversation).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get', 'post'])
    def messages(self, request, pk=None):
        conversation = self.get_object()
        if request.method == 'POST':
            if is_suspended(request.user) and not conversation.booking_id:
                raise PermissionDenied(SUSPENDED_TEXT)
            require_verified_email(request.user)
            try:
                message = services.send_message(conversation, request.user, request.data.get('body', ''))
            except services.MessagingError as exc:
                raise ValidationError(str(exc)) from exc
            return Response(MessageSerializer(message, context={'viewer': request.user}).data,
                            status=status.HTTP_201_CREATED)
        if conversation.participants.filter(pk=request.user.pk).exists():
            services.mark_read(conversation, request.user)
        messages = conversation.messages.select_related('sender')
        return Response(MessageSerializer(messages, many=True, context={'viewer': request.user}).data)

    @action(detail=True, methods=['post'])
    def block(self, request, pk=None):
        conversation = self.get_object()
        other = services.other_participant(conversation, request.user)
        if other is None or not conversation.participants.filter(pk=request.user.pk).exists():
            raise PermissionDenied()
        UserBlock.objects.get_or_create(blocker=request.user, blocked=other)
        return Response({'blocked': True})

    @action(detail=True, methods=['post'])
    def unblock(self, request, pk=None):
        conversation = self.get_object()
        other = services.other_participant(conversation, request.user)
        UserBlock.objects.filter(blocker=request.user, blocked=other).delete()
        return Response({'blocked': False})


class ReportViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    """Members report a member, message, listing or review; admins resolve."""

    serializer_class = ReportSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if is_admin(user):
            queryset = Report.objects.all()
            status_filter = self.request.query_params.get('status')
            return queryset.filter(status=status_filter) if status_filter else queryset
        return Report.objects.filter(reporter=user)

    def get_throttles(self):
        if self.action == 'create':
            self.throttle_scope = 'reports'
            return [*super().get_throttles(), ScopedRateThrottle()]
        return super().get_throttles()

    def perform_create(self, serializer):
        report = serializer.save(reporter=self.request.user)
        from notifications.services import alert_admins

        alert_admins(subject='New report',
                     body=f'{report.get_kind_display()} #{report.object_id}: {report.get_reason_display()}',
                     metadata={'report_id': report.id})

    @action(detail=True, methods=['post'])
    def resolve(self, request, pk=None):
        if not is_admin(request.user):
            raise PermissionDenied()
        report = self.get_object()
        outcome = request.data.get('status', Report.Status.RESOLVED)
        if outcome not in (Report.Status.RESOLVED, Report.Status.DISMISSED):
            raise ValidationError({'status': 'Use resolved or dismissed.'})
        if not str(request.data.get('note', '')).strip():
            raise ValidationError({'note': 'Say what was done. The reporter does not see it; it stays in the history.'})
        before = report.status
        report.status = outcome
        report.resolution_note = str(request.data.get('note', ''))[:2000]
        report.resolved_by = request.user
        report.resolved_at = timezone.now()
        report.save()
        from adminops.audit import record

        record(actor=request.user, action=f'report.{outcome}', obj=report, before=before, after=outcome,
               reason=report.resolution_note)
        return Response(self.get_serializer(report).data)
