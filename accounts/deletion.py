"""Account deletion and "download my data".

Deletion never removes the user row: bookings, payments, refunds, payouts and
disputes point at it and must be kept (tax, accounting, chargebacks). Instead the
row is anonymized and deactivated, every session is ended, and personal data and
identity documents are deleted. What is kept is listed in GO_LIVE_READINESS.md
("Account deletion").
"""

import logging
import uuid

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

logger = logging.getLogger(__name__)

OPEN_TRIP_STATUSES = ('created', 'requested', 'awaiting_payment', 'confirmed', 'in_progress')
OPEN_DEPOSIT_STATUSES = ('scheduled', 'authorized')
OPEN_PAYOUT_STATUSES = ('pending', 'processing', 'failed')
PAID_STATUSES = ('succeeded', 'success')
CLOSED_DISPUTE_STATUSES = ('won', 'lost', 'warning_closed', 'prevented', 'charge_refunded')

BLOCKER_MESSAGES = {
    'open_trips': 'You have trips that are requested, upcoming or in progress (as a renter or on your cars). '
                  'Finish or cancel them first.',
    'pending_payouts': 'Payouts for your cars are still pending. You can delete your account once they are paid.',
    'open_claims': 'A damage or insurance claim is still open on one of your trips.',
    'open_disputes': 'A payment dispute is still open on one of your trips.',
}
REDACTED_MESSAGE = '[Message removed: the sender deleted their account]'


def _owned_org_ids(user):
    from organizations.models import Organization

    return list(Organization.objects.filter(owner=user).values_list('id', flat=True))


def _related_bookings(user):
    from bookings.models import Booking

    return Booking.objects.filter(Q(user=user) | Q(vehicle__organization_id__in=_owned_org_ids(user)))


def deletion_blockers(user) -> list[dict]:
    from insurance.models import Claim
    from payments.models import Deposit, Dispute, Payment
    from trips.models import DamageClaim

    bookings = _related_bookings(user)
    codes = []
    if (bookings.filter(status__in=OPEN_TRIP_STATUSES).exists()
            or Deposit.objects.filter(booking__in=bookings, status__in=OPEN_DEPOSIT_STATUSES).exists()):
        codes.append('open_trips')
    if Payment.objects.filter(organization_id__in=_owned_org_ids(user), status__in=PAID_STATUSES,
                              payout_status__in=OPEN_PAYOUT_STATUSES).exists():
        codes.append('pending_payouts')
    if (DamageClaim.objects.filter(booking__in=bookings, status=DamageClaim.Status.OPEN).exists()
            or Claim.objects.filter(booking__in=bookings,
                                    status__in=(Claim.Status.OPEN, Claim.Status.UNDER_REVIEW)).exists()):
        codes.append('open_claims')
    payments = Payment.objects.filter(booking__in=bookings)
    if (Dispute.objects.filter(payment__in=payments).exclude(status__in=CLOSED_DISPUTE_STATUSES).exists()
            or payments.filter(dispute_status=Payment.DisputeStatus.OPEN).exists()):
        codes.append('open_disputes')
    return [{'code': code, 'message': BLOCKER_MESSAGES[code]} for code in codes]


class DeletionBlocked(Exception):
    def __init__(self, blockers):
        super().__init__('Account deletion is blocked.')
        self.blockers = blockers


def _drop_file(field_file) -> None:
    """Delete a stored file (local disk or S3). Failure is logged, never fatal: the DB reference is cleared anyway."""
    if not field_file:
        return
    try:
        field_file.delete(save=False)
    except Exception:  # noqa: BLE001
        logger.exception('Could not delete a stored file during account deletion')


def delete_account(user) -> None:
    """Anonymize the account and remove personal data. Raises DeletionBlocked if anything is still open."""
    from accounts.models import User
    from adminops.models import AuditLog
    from assets.models import Vehicle
    from insurance.models import BookingInsurance, InsurancePolicy
    from marketplace.models import Favorite, Offer, SaleListing, SavedSearch
    from messaging.models import Message, UserBlock
    from notifications.models import NotificationTask
    from organizations.models import Organization, OrganizationMember
    from users.models import DriverLicense, KYCProfile

    files = []
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)
        # Lock the owner's cars too, so no new booking lands between the check and the commit.
        list(Vehicle.objects.select_for_update().filter(organization__owner=locked).values_list('pk', flat=True))
        blockers = deletion_blockers(locked)
        if blockers:
            raise DeletionBlocked(blockers)
        org_ids = _owned_org_ids(locked)

        # Identity documents: rows and files.
        for kyc in KYCProfile.objects.filter(user=locked):
            files += [kyc.id_document, kyc.ownership_document]
            kyc.delete()
        for licence in DriverLicense.objects.filter(user=locked):
            files += [licence.front_image, licence.back_image]
            licence.delete()
        for proof in BookingInsurance.objects.filter(booking__user=locked).exclude(proof_document=''):
            files.append(proof.proof_document)
            BookingInsurance.objects.filter(pk=proof.pk).update(proof_document='', policy_number='')

        # Owner side: cars unlisted, private location removed, photos and paperwork deleted.
        if org_ids:
            from assets.models import VehicleImage
            from marketplace.models import SaleDocument, SaleListingImage

            for image in VehicleImage.objects.filter(vehicle__organization_id__in=org_ids):
                files.append(image.image)
            VehicleImage.objects.filter(vehicle__organization_id__in=org_ids).delete()
            for vehicle in Vehicle.objects.filter(organization_id__in=org_ids):
                Vehicle.objects.filter(pk=vehicle.pk).update(
                    is_active=False, address_line='', pickup_instructions='', postal_code='',
                    registration_number=f'DELETED-{vehicle.pk}',
                )
            for image in SaleListingImage.objects.filter(listing__organization_id__in=org_ids):
                files.append(image.image)
            SaleListingImage.objects.filter(listing__organization_id__in=org_ids).delete()
            for doc in SaleDocument.objects.filter(listing__organization_id__in=org_ids):
                files.append(doc.file)
            SaleDocument.objects.filter(listing__organization_id__in=org_ids).delete()
            SaleListing.objects.filter(organization_id__in=org_ids).exclude(
                status=SaleListing.Status.SOLD).update(status=SaleListing.Status.WITHDRAWN)
            for policy in InsurancePolicy.objects.filter(organization_id__in=org_ids).exclude(document=''):
                files.append(policy.document)
                InsurancePolicy.objects.filter(pk=policy.pk).update(document='')
            Organization.objects.filter(pk__in=org_ids).update(name='Deleted owner', is_verified=False)

        # Buyer side and the rest of the personal footprint.
        Offer.objects.filter(buyer=locked, status__in=(Offer.Status.PENDING, Offer.Status.COUNTERED)).update(
            status=Offer.Status.WITHDRAWN)
        Offer.objects.filter(buyer=locked).update(message='')
        from bookings.models import Booking

        Booking.objects.filter(user=locked).update(renter_message='')
        Message.objects.filter(sender=locked).update(body=REDACTED_MESSAGE)
        Favorite.objects.filter(user=locked).delete()
        SavedSearch.objects.filter(user=locked).delete()
        UserBlock.objects.filter(Q(blocker=locked) | Q(blocked=locked)).delete()
        NotificationTask.objects.filter(user=locked).delete()
        OrganizationMember.objects.filter(user=locked).exclude(organization_id__in=org_ids).delete()
        _delete_push_devices(locked)

        User.objects.filter(pk=locked.pk).update(
            email=f'deleted-{uuid.uuid4().hex}@deleted.invalid', first_name='', last_name='', phone_number='',
            is_active=False, is_staff=False, is_superuser=False, role=User.Role.MEMBER, is_kyc_verified=False, email_verified_at=None,
            email_verification_deadline=None, deleted_at=timezone.now(),
            session_version=F('session_version') + 1,
        )
        locked.refresh_from_db()
        locked.set_unusable_password()
        locked.save(update_fields=['password'])
        AuditLog.objects.create(actor=None, action='account deleted', metadata={'user_id': str(locked.pk)})

        def _remove_files():
            for field_file in files:
                _drop_file(field_file)

        transaction.on_commit(_remove_files)


def _delete_push_devices(user) -> None:
    try:
        from notifications.models import PushDevice
    except ImportError:  # push devices arrive with the push notifications change
        return
    PushDevice.objects.filter(user=user).delete()


def _iso(value):
    return value.isoformat() if value else None


def export_user_data(user) -> dict:
    """Everything we hold about the user, as plain JSON (files are listed, not attached)."""
    from bookings.models import Booking
    from marketplace.models import Favorite, Offer, SaleListing, SavedSearch
    from messaging.models import Message
    from payments.models import Payment
    from trips.models import Review
    from users.models import DriverLicense, KYCProfile

    org_ids = _owned_org_ids(user)
    data = {
        'generated_at': timezone.now().isoformat(),
        'profile': {
            'id': str(user.pk), 'email': user.email, 'first_name': user.first_name, 'last_name': user.last_name,
            'phone_number': user.phone_number, 'country': user.country, 'created_at': _iso(user.created_at),
            'email_verified_at': _iso(user.email_verified_at), 'is_kyc_verified': user.is_kyc_verified,
        },
        'bookings_as_renter': [
            {'id': b.id, 'vehicle': str(b.vehicle), 'status': b.status, 'start_at': _iso(b.start_at),
             'end_at': _iso(b.end_at), 'total_amount': str(b.total_amount), 'currency': b.currency,
             'renter_message': getattr(b, 'renter_message', '')}
            for b in Booking.objects.filter(user=user).select_related('vehicle')
        ],
        'bookings_on_my_cars': [
            {'id': b.id, 'vehicle': str(b.vehicle), 'status': b.status, 'start_at': _iso(b.start_at),
             'end_at': _iso(b.end_at), 'total_amount': str(b.total_amount), 'currency': b.currency}
            for b in Booking.objects.filter(vehicle__organization_id__in=org_ids).select_related('vehicle')
        ],
        'payments': [
            {'id': p.id, 'booking': p.booking_id, 'amount': str(p.amount), 'currency': p.currency,
             'status': p.status, 'created_at': _iso(getattr(p, 'created_at', None))}
            for p in Payment.objects.filter(customer=user)
        ],
        'cars': [],
        'sale_listings': [
            {'id': s.id, 'title': str(s), 'status': s.status, 'asking_price': str(s.asking_price)}
            for s in SaleListing.objects.filter(organization_id__in=org_ids)
        ],
        'offers_made': [
            {'id': o.id, 'listing': o.listing_id, 'amount': str(o.amount), 'status': o.status,
             'created_at': _iso(getattr(o, 'created_at', None))}
            for o in Offer.objects.filter(buyer=user)
        ],
        'messages_sent': [
            {'conversation': m.conversation_id, 'body': m.body, 'sent_at': _iso(m.created_at)}
            for m in Message.objects.filter(sender=user)
        ],
        'reviews_written': [
            {'booking': r.booking_id, 'rating': r.rating, 'comment': r.comment, 'created_at': _iso(r.created_at)}
            for r in Review.objects.filter(author=user)
        ],
        'favorites': [
            {'vehicle': f.vehicle_id, 'sale_listing': f.sale_listing_id} for f in Favorite.objects.filter(user=user)
        ],
        'saved_searches': [
            {'name': s.name, 'kind': s.kind, 'params': s.params} for s in SavedSearch.objects.filter(user=user)
        ],
        'identity': {},
        'files_we_hold': [],
    }
    from assets.models import Vehicle

    for v in Vehicle.objects.filter(organization_id__in=org_ids):
        data['cars'].append({
            'id': v.id, 'name': str(v), 'year': v.year, 'make': v.make, 'model': v.model, 'city': v.city,
            'state': v.state, 'postal_code': v.postal_code, 'address_line': v.address_line,
            'registration_number': v.registration_number, 'daily_rate': str(v.daily_rate or ''),
            'is_active': v.is_active,
        })
    kyc = KYCProfile.objects.filter(user=user).first()
    if kyc:
        data['identity']['owner_verification'] = {
            'legal_name': kyc.legal_name, 'document_type': kyc.document_type, 'document_number': kyc.document_number,
            'status': kyc.status, 'submitted_at': _iso(kyc.submitted_at)}
        data['files_we_hold'] += [name for name, f in (('ID document', kyc.id_document),
                                                       ('Ownership document', kyc.ownership_document)) if f]
    licence = DriverLicense.objects.filter(user=user).first()
    if licence:
        data['identity']['driving_licence'] = {
            'legal_name': licence.legal_name, 'license_number': licence.license_number,
            'issuing_country': licence.issuing_country, 'issuing_region': licence.issuing_region,
            'expiry_date': _iso(licence.expiry_date), 'date_of_birth': _iso(licence.date_of_birth),
            'status': licence.status}
        data['files_we_hold'] += [name for name, f in (('Licence front', licence.front_image),
                                                       ('Licence back', licence.back_image)) if f]
    try:
        from notifications.models import NotificationPreference

        prefs = NotificationPreference.objects.filter(user=user).first()
        if prefs:
            data['notification_settings'] = prefs.as_dict()
    except ImportError:
        pass
    return data
