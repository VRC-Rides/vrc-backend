from rest_framework import serializers

from .models import Booking


class BookingSerializer(serializers.ModelSerializer):
    user_email = serializers.SerializerMethodField()
    city = serializers.SerializerMethodField()

    class Meta:
        model = Booking
        fields = [
            "id",
            "user",
            "package",
            "vehicle",
            "start_at",
            "end_at",
            "status",
            "total_amount",
            "created_at",
            "user_email",
            "city",
        ]
        read_only_fields = ["id", "created_at", "total_amount", "status"]
        extra_kwargs = {
            "user": {"required": False},
        }

    def get_user_email(self, obj: Booking) -> str | None:
        user = getattr(obj, "user", None)
        return getattr(user, "email", None) if user is not None else None

    def get_city(self, obj: Booking) -> str | None:
        vehicle = getattr(obj, "vehicle", None)
        return getattr(vehicle, "city", None) if vehicle is not None else None
