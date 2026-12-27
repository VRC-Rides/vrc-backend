from rest_framework import serializers

from .models import Conversation, Message, Report


class MessageSerializer(serializers.ModelSerializer):
    is_mine = serializers.SerializerMethodField()
    sender_name = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = ['id', 'body', 'created_at', 'read_at', 'is_mine', 'sender_name']
        read_only_fields = fields

    def get_is_mine(self, obj):
        viewer = self.context.get('viewer')
        return obj.sender_id == getattr(viewer, 'id', None)

    def get_sender_name(self, obj):
        return obj.sender.first_name or 'Member'


class ConversationSerializer(serializers.ModelSerializer):
    subject = serializers.SerializerMethodField()
    other_party = serializers.SerializerMethodField()
    unread_count = serializers.SerializerMethodField()
    last_message = serializers.SerializerMethodField()
    last_message_mine = serializers.SerializerMethodField()
    blocked = serializers.SerializerMethodField()

    class Meta:
        model = Conversation
        fields = ['id', 'booking', 'sale_listing', 'subject', 'other_party', 'unread_count', 'last_message',
                  'last_message_mine',
                  'last_message_at', 'blocked', 'created_at']
        read_only_fields = fields

    def _viewer(self):
        return self.context.get('viewer')

    def get_subject(self, obj):
        if obj.booking_id:
            return {'type': 'booking', 'id': obj.booking_id, 'title': obj.booking.vehicle.name}
        listing = obj.sale_listing
        return {'type': 'sale_listing', 'id': obj.sale_listing_id, 'title': listing.title}

    def get_other_party(self, obj):
        viewer = self._viewer()
        other = next((p for p in obj.participants.all() if p.id != getattr(viewer, 'id', None)), None)
        return {'id': other.id, 'first_name': other.first_name or 'Member'} if other else None

    def get_unread_count(self, obj):
        viewer = self._viewer()
        return obj.messages.filter(read_at__isnull=True).exclude(sender=viewer).count()

    def get_last_message(self, obj):
        message = obj.messages.order_by('-created_at', '-id').first()
        return message.body[:140] if message else ''

    def get_last_message_mine(self, obj):
        message = obj.messages.order_by('-created_at', '-id').first()
        return bool(message and message.sender_id == getattr(self._viewer(), 'id', None))

    def get_blocked(self, obj):
        from .services import is_blocked

        viewer = self._viewer()
        other = next((p for p in obj.participants.all() if p.id != getattr(viewer, 'id', None)), None)
        return is_blocked(viewer, other)


class ConversationStartSerializer(serializers.Serializer):
    booking = serializers.IntegerField(required=False)
    sale_listing = serializers.IntegerField(required=False)
    body = serializers.CharField(required=False, allow_blank=True, max_length=4000)

    def validate(self, attrs):
        if bool(attrs.get('booking')) == bool(attrs.get('sale_listing')):
            raise serializers.ValidationError('Give either booking or sale_listing.')
        return attrs


class ReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = Report
        fields = ['id', 'kind', 'object_id', 'reason', 'details', 'status', 'resolution_note', 'resolved_at',
                  'created_at']
        read_only_fields = ['id', 'status', 'resolution_note', 'resolved_at', 'created_at']
