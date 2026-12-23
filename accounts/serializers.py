from rest_framework import serializers

from .models import User


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            'id',
            'email',
            'first_name',
            'last_name',
            'country',
            'role',
            'phone_number',
            'is_kyc_verified',
            'is_active',
            'is_staff',
            'created_at',
        ]
        read_only_fields = [
            'email',
            'country',
            'id',
            'role',
            'is_kyc_verified',
            'is_active',
            'is_staff',
            'created_at',
        ]
