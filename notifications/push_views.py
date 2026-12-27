import re

from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import NotificationPreference, PushDevice

EXPO_TOKEN = re.compile(r'^(ExponentPushToken|ExpoPushToken)\[[A-Za-z0-9_\-]{1,180}\]$')


class _DeviceSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=200)
    platform = serializers.ChoiceField(choices=PushDevice.Platform.choices)

    def validate_token(self, value):
        if not EXPO_TOKEN.match(value.strip()):
            raise serializers.ValidationError('Not an Expo push token.')
        return value.strip()


class PushDeviceView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        data = _DeviceSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        # A token belongs to one install: if someone else logged in on it before, it moves to this user.
        device, created = PushDevice.objects.update_or_create(
            token=data.validated_data['token'],
            defaults={'user': request.user, 'platform': data.validated_data['platform']},
        )
        return Response({'token': device.token, 'platform': device.platform},
                        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class PushDeviceRemoveView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        PushDevice.objects.filter(user=request.user, token=str(request.data.get('token') or '')).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class _PreferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationPreference
        fields = list(NotificationPreference.FIELDS)


class NotificationSettingsView(APIView):
    permission_classes = [IsAuthenticated]

    def _prefs(self, user):
        prefs, _ = NotificationPreference.objects.get_or_create(user=user)
        return prefs

    def get(self, request):
        return Response(_PreferenceSerializer(self._prefs(request.user)).data)

    def patch(self, request):
        serializer = _PreferenceSerializer(self._prefs(request.user), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
