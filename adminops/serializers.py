from rest_framework import serializers

from .models import AnalyticsSnapshot, AuditLog, ContactMessage


class AnalyticsSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnalyticsSnapshot
        fields = '__all__'
        read_only_fields = ['id', 'captured_at']


class AuditLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditLog
        fields = '__all__'
        read_only_fields = ['id', 'created_at']


class ContactMessageSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120, trim_whitespace=True)
    email = serializers.EmailField(max_length=254)
    topic = serializers.ChoiceField(choices=ContactMessage.Topic.choices)
    message = serializers.CharField(min_length=10, max_length=5000, trim_whitespace=True)
    # Honeypot: hidden in the form, so only bots fill it in.
    website = serializers.CharField(required=False, allow_blank=True, max_length=200)
