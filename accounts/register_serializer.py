from rest_framework import serializers

from .models import User


class RegisterSerializer(serializers.Serializer):
    """One signup for everyone: the same account can rent, buy and list cars.

    `role` is accepted for older clients but ignored (no customer/host split).
    """

    email = serializers.EmailField(required=True, max_length=254)
    password = serializers.CharField(required=True, write_only=True, min_length=8, max_length=128)
    # Asked later, when a booking or a listing needs it (short sign-up, 2026-12-28).
    country = serializers.ChoiceField(required=False, default=User.Country.US, choices=[User.Country.US, User.Country.CA])
    first_name = serializers.CharField(required=False, allow_blank=True, max_length=120)
    last_name = serializers.CharField(required=False, allow_blank=True, max_length=120)
    phone_number = serializers.CharField(required=False, allow_blank=True, max_length=20)
    role = serializers.CharField(required=False, allow_blank=True, write_only=True)
    accept_terms = serializers.BooleanField(required=False, default=True)

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value.lower()

    def validate_password(self, value):
        from django.contrib.auth.password_validation import validate_password

        validate_password(value)
        return value

    def validate_accept_terms(self, value):
        if value is False:
            raise serializers.ValidationError("You must accept the terms to create an account.")
        return value
