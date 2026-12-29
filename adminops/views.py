from django.db import transaction
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet, ReadOnlyModelViewSet

from vrcrides.permissions import IsAdminOnly
from .models import AnalyticsSnapshot, AuditLog, ContactMessage
from .serializers import AnalyticsSnapshotSerializer, AuditLogSerializer, ContactMessageSerializer


class AnalyticsSnapshotViewSet(ModelViewSet):
    queryset = AnalyticsSnapshot.objects.all().order_by('-id')
    serializer_class = AnalyticsSnapshotSerializer
    permission_classes = [IsAdminOnly]


class AuditLogViewSet(ReadOnlyModelViewSet):
    """The history can be read, never changed or deleted (the model refuses too)."""
    queryset = AuditLog.objects.select_related('actor').all().order_by('-id')
    serializer_class = AuditLogSerializer
    permission_classes = [IsAdminOnly]


class ContactThrottle(ScopedRateThrottle):
    scope_attr = 'throttle_scope'


class ContactView(APIView):
    """Public contact form. Saves the message and forwards it to SUPPORT_EMAIL."""

    permission_classes = (AllowAny,)
    throttle_classes = (ContactThrottle,)
    throttle_scope = 'contact'
    http_method_names = ['post', 'options']

    def post(self, request):
        ser = ContactMessageSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        if data.get('website'):
            # A bot filled the hidden field: look successful, keep nothing.
            return Response({'ok': True}, status=status.HTTP_201_CREATED)
        user = request.user if request.user.is_authenticated else None
        msg = ContactMessage.objects.create(
            user=user, name=data['name'], email=data['email'], topic=data['topic'], message=data['message'],
        )
        from .tasks import send_contact_message

        transaction.on_commit(lambda: send_contact_message.delay(msg.id))
        return Response({'ok': True}, status=status.HTTP_201_CREATED)

