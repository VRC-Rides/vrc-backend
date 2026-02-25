from rest_framework import serializers

from .models import KYCProfile


class KYCProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = KYCProfile
        fields = '__all__'
        read_only_fields = ['id', 'submitted_at']
