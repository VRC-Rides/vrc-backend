from rest_framework import serializers

from .models import KYCProfile


class KYCProfileSerializer(serializers.ModelSerializer):
    user_email = serializers.EmailField(source='user.email', read_only=True)

    class Meta:
        model = KYCProfile
        fields = ['id', 'user', 'user_email', 'document_type', 'document_number', 'status', 'submitted_at', 'reviewed_at']
        read_only_fields = ['id', 'user', 'submitted_at', 'reviewed_at', 'status', 'user_email']
