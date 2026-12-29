from django.db import IntegrityError, transaction
from django.utils import timezone

from bookings.services import role_for
from vrcrides.access import is_admin

from .models import Conversation, Message, UserBlock


class MessagingError(Exception):
    pass


def _get_or_create(lookup: dict, participants):
    try:
        with transaction.atomic():
            conversation, created = Conversation.objects.get_or_create(**lookup)
            if created:
                conversation.participants.set([p for p in participants if p is not None])
    except IntegrityError:
        conversation = Conversation.objects.get(**lookup)
    return conversation


def conversation_for_booking(booking, user) -> Conversation:
    if role_for(user, booking) not in ('renter', 'owner'):
        raise MessagingError('Only the renter and the owner can message about this booking.')
    owner = booking.vehicle.organization.owner
    return _get_or_create({'booking': booking}, [booking.user, owner])


def post_booking_message(booking) -> Message | None:
    """The renter's note from the booking form becomes the first message of this booking's conversation, once the
    owner is told about the booking. Only this booking's conversation (never another car's); once only; no extra
    email (the booking email already carries it)."""
    body = (booking.renter_message or '').strip()
    org = booking.vehicle.organization
    if not body or org is None or not org.owner_id:
        return None
    conversation = _get_or_create({'booking': booking}, [booking.user, org.owner])
    existing = conversation.messages.filter(sender=booking.user, body=body[:4000]).first()
    if existing is not None:
        return existing
    message = Message.objects.create(conversation=conversation, sender=booking.user, body=body[:4000])
    Conversation.objects.filter(pk=conversation.pk).update(last_message_at=message.created_at)
    return message


def conversation_for_listing(listing, user) -> Conversation:
    from marketplace.services import is_seller

    if is_seller(user, listing):
        raise MessagingError('Buyers start conversations about a listing; reply in your inbox.')
    if listing.status not in ('active', 'under_offer'):
        raise MessagingError('This listing is not open for questions.')
    return _get_or_create({'sale_listing': listing, 'buyer': user}, [user, listing.organization.owner])


def other_participant(conversation, user):
    return conversation.participants.exclude(pk=user.pk).first()


def is_blocked(a, b) -> bool:
    if a is None or b is None:
        return False
    return UserBlock.objects.filter(blocker=a, blocked=b).exists() or UserBlock.objects.filter(
        blocker=b, blocked=a).exists()


def can_read(conversation, user) -> bool:
    return is_admin(user) or conversation.participants.filter(pk=user.pk).exists()


def send_message(conversation, sender, body: str) -> Message:
    body = (body or '').strip()
    if not body:
        raise MessagingError('Write a message.')
    if len(body) > 4000:
        raise MessagingError('Messages can be up to 4000 characters.')
    if not conversation.participants.filter(pk=sender.pk).exists():
        raise MessagingError('You are not part of this conversation.')
    recipient = other_participant(conversation, sender)
    if is_blocked(sender, recipient):
        raise MessagingError('You cannot message this member.')
    had_unread = Message.objects.filter(conversation=conversation, sender=sender, read_at__isnull=True).exists()
    message = Message.objects.create(conversation=conversation, sender=sender, body=body)
    Conversation.objects.filter(pk=conversation.pk).update(last_message_at=message.created_at)
    if recipient is not None and not had_unread:
        # One email per unread streak, not one per message.
        from notifications.services import notify

        notify(user=recipient, event='new_message', context={
            'sender': sender.first_name or 'A member', 'preview': body[:140], 'conversation_id': conversation.id,
        })
    return message


def mark_read(conversation, reader) -> int:
    return Message.objects.filter(conversation=conversation, read_at__isnull=True).exclude(sender=reader).update(
        read_at=timezone.now())
