"""Build the QA sample emails (see catalog.py): (number, audience, event, subject, text, html)."""

import re
from types import SimpleNamespace

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from .catalog import ACCOUNT_EVENTS, ADDRESS, BASE, CAR, CATALOG, sample_context
from .compose import compose
from .emails import TOTAL_EVENTS
from .html_email import FOOTER_ACCOUNT, build_html

# Events that, in the product, have no booking in their context: no car, times or amounts block.
NO_BOOKING = {'offer_received', 'offer_countered', 'offer_accepted_buyer', 'offer_accepted_seller', 'offer_closed',
              'offer_cancelled', 'offer_expired', 'offer_declined', 'new_message', 'saved_search_match',
              'verification_submitted', 'verification_approved', 'verification_rejected', 'owner_payout_failed',
              'admin_alert', 'payout_sent_no_booking'}
BOOKING_KEYS = ('pickup_text', 'return_text', 'facts_total', 'vehicle_name', 'booking_id', 'start_date', 'end_date', 'deadline',
                'total_amount', 'amount')


def _sample_car() -> tuple[str, str]:
    """Photo URL and name of the first car with a photo in this database (QA cars are made up), else ('', '').

    The name goes with the photo so a sample never shows one car's picture under another car's name.
    """
    try:
        from assets.models import Vehicle

        from .facts import vehicle_image_url

        vehicle = Vehicle.objects.filter(images__isnull=False).order_by('id').first()
        if vehicle is None:
            return '', ''
        image = vehicle_image_url(vehicle)
        return (image, vehicle.name) if image else ('', '')
    except Exception:  # noqa: BLE001 - a missing photo never stops the samples
        return '', ''


def _rename_car(value, name: str):
    if isinstance(value, str):
        return value.replace(CAR, name)
    if isinstance(value, dict):
        return {k: _rename_car(v, name) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_rename_car(v, name) for v in value)
    return value


def _account_sample(event: str) -> tuple[str, str, str]:
    from accounts import emails as acc

    user = SimpleNamespace(pk='00000000-0000-0000-0000-000000000000', first_name='Sam', email='sam@example.com')
    if event == 'email_verification':
        subject, body = acc.verification_message(user)
    elif event == 'password_reset':
        subject, body = acc.password_reset_message(user, 'sample', 'sample-token')
    elif event == 'password_changed':
        subject, body = acc.password_changed_message(user)
    else:
        subject, body = acc.account_deleted_message('Sam')
    return subject, body, build_html(subject, body, footer_reason=FOOTER_ACCOUNT)


def build_samples(image_url: str | None = None) -> list[dict]:
    image, car_name = _sample_car() if image_url is None else (image_url, '')
    out = []
    total = len(CATALOG)
    for number, (audience, event, status, _trigger, extra) in enumerate(CATALOG, start=1):
        if event in ACCOUNT_EVENTS:
            subject, text, html = _account_sample(event)
        else:
            ctx = sample_context(extra)
            if car_name:
                ctx = _rename_car(ctx, car_name)
            if event in NO_BOOKING:
                for key in BOOKING_KEYS:
                    if key not in extra:
                        ctx.pop(key, None)
                ctx.pop('pickup_text', None)
                ctx.pop('return_text', None)
            if audience not in ('Renter', 'Guest') or event not in TOTAL_EVENTS:
                ctx.pop('facts_total', None)
            ctx['vehicle_image'] = image
            fix = None
            if audience == 'Guest':
                base = settings.FRONTEND_BASE_URL.rstrip('/')
                fix = lambda t, b=base: re.sub(re.escape(b) + r'/(dashboard|booking)[^\s]*', f'{b}/trip/sample-link', t)  # noqa: E731
            subject, text, html = compose(event, ctx, link_fix=fix, enrich_facts=False)
        out.append({'number': number, 'total': total, 'audience': audience, 'event': event, 'status': status,
                    'subject': f'[QA {number:02d}/{total}] {subject}', 'text': text, 'html': html})
    return out


def send_sample(sample: dict, to: str) -> None:
    message = EmailMultiAlternatives(sample['subject'], sample['text'], settings.DEFAULT_FROM_EMAIL, [to])
    message.attach_alternative(sample['html'], 'text/html')
    message.send(fail_silently=False)
