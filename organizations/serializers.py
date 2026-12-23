from rest_framework import serializers

from .models import Organization


class OrganizationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = ["id", "name", "is_verified", "country", "is_personal", "created_at"]
        read_only_fields = ["id", "is_verified", "country", "is_personal", "created_at"]
