from rest_framework import serializers

from .models import NotificationTask


class NotificationTaskSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationTask
        fields = '__all__'
        read_only_fields = ['id', 'created_at']
