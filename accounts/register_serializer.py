from rest_framework import serializers

from .models import User


class RegisterSerializer(serializers.Serializer):
    email = serializers.EmailField(required=True, max_length=254)
    password = serializers.CharField(required=True, write_only=True, min_length=8, max_length=128)
    role = serializers.ChoiceField(required=True, choices=[User.Role.CUSTOMER, User.Role.HOST_STAFF])
    country = serializers.ChoiceField(required=True, choices=[User.Country.US, User.Country.IN])
    first_name = serializers.CharField(required=False, allow_blank=True, max_length=120)
    last_name = serializers.CharField(required=False, allow_blank=True, max_length=120)
    organization_name = serializers.CharField(required=False, allow_blank=True, max_length=200)

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate(self, attrs):
        role = attrs.get("role")
        org_name = (attrs.get("organization_name") or "").strip()
        if role == User.Role.HOST_STAFF and org_name:
            attrs["organization_name"] = org_name
        else:
            attrs["organization_name"] = ""
        return attrs
