"""
Test helpers: factories for an approved owner with a bookable car, and an
in-memory fake Stripe gateway (no network, records every call and key).
"""

from datetime import timedelta
from decimal import Decimal
from itertools import count
from unittest.mock import patch

from django.utils import timezone

from accounts.models import User
from assets.models import Vehicle, VehicleImage
from organizations.models import Organization, OrganizationMember
from payments.models import OrganizationPaymentSettings

_seq = count(1)


def _real_png() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new('RGB', (8, 8), (150, 30, 30)).save(out, 'PNG')
    return out.getvalue()


# A real (decodable) photo: uploads are re-encoded, so magic bytes alone are no longer enough.
REAL_PNG = _real_png()


def page_rows(data):
    """The cars of a search answer: its `results` page (search lists come in pages)."""
    return data['results'] if isinstance(data, dict) and 'results' in data else data


def make_user(email=None, *, admin=False, country='US', password='Pass@12345', **extra):
    n = next(_seq)
    return User.objects.create_user(
        email=email or f'user{n}@test.com',
        password=password,
        role=User.Role.ADMIN if admin else User.Role.MEMBER,
        country=country,
        is_staff=admin,
        first_name=extra.pop('first_name', f'User{n}'),
        last_name=extra.pop('last_name', 'Test'),
        **extra,
    )


def make_org(owner, *, approved=True, payouts=True, country='US'):
    org = Organization.objects.create(name=f'{owner.email} garage', owner=owner, is_verified=approved,
                                      country=country)
    OrganizationMember.objects.create(user=owner, organization=org, role=OrganizationMember.Role.OWNER)
    OrganizationPaymentSettings.objects.create(
        organization=org,
        stripe_account_id=f'acct_{org.id}' if payouts else '',
        stripe_account_country=country if payouts else '',
        stripe_payouts_enabled=payouts,
        stripe_details_submitted=payouts,
        stripe_charges_enabled=payouts,
        stripe_transfers_active=payouts,
    )
    return org


def make_car(org, *, year=1977, make='Chevrolet', model='Corvette', daily_rate='200.00', weekend_rate=None,
             deposit='0', instant=True, policy='flexible', country=None, state=None, photo=True, insured=True,
             **extra):
    n = next(_seq)
    country = country or org.country
    vehicle = Vehicle.objects.create(
        organization=org,
        name='',
        year=year,
        make=make,
        model=model,
        country=country,
        state=state or ('ON' if country == 'CA' else 'ID'),
        city=extra.pop('city', 'Toronto' if country == 'CA' else 'Boise'),
        registration_number=extra.pop('registration_number', None) or f'REG-{n}',
        daily_rate=Decimal(daily_rate) if daily_rate is not None else None,
        weekend_rate=Decimal(weekend_rate) if weekend_rate else None,
        security_deposit=Decimal(deposit),
        instant_book=instant,
        cancellation_policy=policy,
        drive_mode=extra.pop('drive_mode', Vehicle.DriveMode.CHAUFFEUR_ONLY),
        **extra,
    )
    if photo:
        VehicleImage.objects.create(vehicle=vehicle, image=f'vehicles/{vehicle.id}/photo.jpg', position=1)
    if insured:  # BOOKINGS_REQUIRE_INSURANCE is on by default: give the car a verified owner policy
        from insurance.models import InsurancePolicy

        today = timezone.now().date()
        InsurancePolicy.objects.create(
            organization=org, vehicle=vehicle, policy_number=f'POL-{vehicle.registration_number}', provider_name='Test Insurer',
            coverage_amount=Decimal('100000'), active_from=today - timedelta(days=30),
            active_to=today + timedelta(days=365), status=InsurancePolicy.Status.VERIFIED,
        )
    return vehicle


def owner_with_car(**car_kwargs):
    country = car_kwargs.pop('org_country', car_kwargs.get('country') or 'US')
    owner = make_user(country=country)
    org = make_org(owner, country=country)
    return owner, org, make_car(org, **car_kwargs)


def days_from_now(days, hours=0):
    return timezone.now() + timedelta(days=days, hours=hours)


class FakeStripe:
    """Stand-in for payments.gateways.stripe.StripeGateway."""

    def __init__(self, *, settle_currency=None, exchange_rate=None):
        self.calls = []
        self.intents = {}
        self.settle_currency = settle_currency
        self.exchange_rate = exchange_rate
        self.fail_transfer = False
        self.fail_hold = False
        self.cancel_raises_status = None  # e.g. 'succeeded' to simulate the race
        self.settlement_pending = False  # True: charge has no balance_transaction yet (async capture)
        self.fail_refund = False
        self.capture_error = None  # raised by capture_intent while set
        self.capture_error_status = None  # intent status to leave behind when capture fails (e.g. 'canceled')
        self.transfers = {}  # idempotency key -> transfer, as Stripe stores them
        self.transfer_lost_response = False  # True: transfer is created but the response never arrives
        # Definite Stripe errors (Stripe answered). Like Stripe, the answer is saved under the
        # idempotency key and replayed for that key. *_after_create: the object is created first.
        self.refund_error = None
        self.refund_error_after_create = None
        self.transfer_error = None
        self.transfer_error_after_create = None
        self.reversal_error = None
        self.saved_errors = {}  # idempotency key -> error Stripe replays
        self.refunds = {}  # idempotency key -> refund created through the API
        self.external_refunds = []  # refunds made in the Stripe dashboard
        self.reversals = []
        # Owner accounts (Accounts v2). v2 replays a *successful* create for the same key, but
        # does not replay errors. account id -> readiness as StripeGateway.retrieve_account returns it.
        self.accounts = {}
        self.account_keys = {}  # idempotency key -> account id
        self.account_params = {}  # idempotency key -> parameters first used with it
        self.account_error = None  # raised by every create while set (Stripe answered with an error)
        self.account_lost_response = False  # True: next create succeeds at Stripe but the answer is lost
        self.account_link_error = None
        self.retrieve_account_error = None
        self.closed_accounts = []
        self.event_accounts = {}  # v2 event id -> data.account_id (v2.core.account_link.returned)
        self._n = count(1)

    def _replay(self, key):
        if key in self.saved_errors:
            raise self.saved_errors[key]

    def _answer_error(self, key, error):
        if error is not None:
            if key:
                self.saved_errors[key] = error
            raise error

    def _record(self, name, **kwargs):
        self.calls.append((name, kwargs))

    def keys(self, name):
        return [kw.get('idempotency_key') for n, kw in self.calls if n == name]

    def count(self, name):
        return sum(1 for n, _ in self.calls if n == name)

    def ensure_customer(self, *, user):
        self._record('ensure_customer', user=user.id)
        return user.stripe_customer_id or f'cus_{user.id.hex[:8]}'

    def charge_customer(self, amount, currency, metadata, *, idempotency_key=None, customer_id=None,
                        capture_method='automatic'):
        self._record('charge_customer', amount=amount, currency=currency, metadata=metadata,
                     idempotency_key=idempotency_key, customer_id=customer_id, capture_method=capture_method)
        for intent in self.intents.values():
            if intent.get('idempotency_key') == idempotency_key and idempotency_key:
                return dict(intent)
        intent_id = f'pi_{next(self._n)}'
        intent = {'id': intent_id, 'status': 'requires_payment_method', 'client_secret': f'{intent_id}_secret',
                  'amount': amount, 'currency': currency, 'idempotency_key': idempotency_key,
                  'capture_method': capture_method}
        self.intents[intent_id] = intent
        return dict(intent)

    def set_status(self, intent_id, status):
        self.intents.setdefault(intent_id, {'id': intent_id, 'client_secret': f'{intent_id}_secret'})['status'] = status

    def retrieve_intent(self, intent_id):
        self._record('retrieve_intent', intent_id=intent_id)
        intent = self.intents.get(intent_id) or {'id': intent_id, 'status': 'requires_payment_method',
                                                 'client_secret': f'{intent_id}_secret'}
        return dict(intent)

    def cancel_intent(self, intent_id, *, idempotency_key):
        self._record('cancel_intent', intent_id=intent_id, idempotency_key=idempotency_key)
        if self.cancel_raises_status:
            self.set_status(intent_id, self.cancel_raises_status)
            raise RuntimeError('This PaymentIntent cannot be canceled.')
        self.set_status(intent_id, 'canceled')
        return {'id': intent_id, 'status': 'canceled'}

    def capture_intent(self, intent_id, *, idempotency_key):
        """Charge a held card. capture_error: Stripe refuses (e.g. the hold expired at the bank)."""
        self._record('capture_intent', intent_id=intent_id, idempotency_key=idempotency_key)
        intent = self.intents.get(intent_id, {})
        if intent.get('status') == 'succeeded':
            return dict(intent)
        if self.capture_error is not None:
            if self.capture_error_status:
                self.set_status(intent_id, self.capture_error_status)
            raise self.capture_error
        if intent.get('status') != 'requires_capture':
            raise RuntimeError(f"This PaymentIntent could not be captured because it has a status of {intent.get('status')}.")
        self.set_status(intent_id, 'succeeded')
        return dict(self.intents[intent_id])

    def get_charge_settlement(self, intent_id):
        self._record('get_charge_settlement', intent_id=intent_id)
        intent = self.intents.get(intent_id, {})
        if self.settlement_pending:
            return {'charge_id': f'ch_{intent_id}', 'payment_method_id': 'pm_card', 'settlement_currency': '',
                    'settlement_amount': None, 'exchange_rate': None}
        amount = Decimal(str(intent.get('amount') or 0))
        currency = (intent.get('currency') or 'USD').upper()
        settle = (self.settle_currency or currency).upper()
        rate = self.exchange_rate if settle != currency else None
        settled = (amount * Decimal(str(rate))).quantize(Decimal('0.01')) if rate else amount
        return {'charge_id': f'ch_{intent_id}', 'payment_method_id': 'pm_card', 'settlement_currency': settle,
                'settlement_amount': settled, 'exchange_rate': Decimal(str(rate)) if rate else None}

    def transfer_to_host(self, organization, amount, currency, *, idempotency_key=None, source_transaction=None,
                         transfer_group=None, metadata=None):
        self._record('transfer_to_host', organization=organization.id, amount=amount, currency=currency,
                     idempotency_key=idempotency_key, source_transaction=source_transaction)
        if self.fail_transfer:
            raise RuntimeError('Stripe transfer failed')
        self._replay(idempotency_key)
        self._answer_error(idempotency_key, self.transfer_error)
        existing = self.transfers.get(idempotency_key)
        if existing:
            if (existing['amount'], existing['currency']) != (amount, currency):
                raise RuntimeError('Keys for idempotent requests can only be used with the same parameters.')
            return {'id': existing['id'], 'status': 'succeeded'}
        self.transfers[idempotency_key] = {
            'id': f'tr_{idempotency_key}', 'amount': amount, 'currency': currency, 'transfer_group': transfer_group,
            'metadata': dict(metadata or {}), 'amount_reversed': Decimal('0'),
        }
        if self.transfer_lost_response:
            raise RuntimeError('Network error: no response from Stripe')
        self._answer_error(idempotency_key, self.transfer_error_after_create)
        return {'id': f'tr_{idempotency_key}', 'status': 'succeeded'}

    def list_transfers(self, *, transfer_group):
        self._record('list_transfers', transfer_group=transfer_group)
        return [dict(t) for t in self.transfers.values() if t['transfer_group'] == transfer_group]

    def reverse_transfer(self, transfer_id, amount, *, idempotency_key, metadata=None):
        self._record('reverse_transfer', transfer_id=transfer_id, amount=amount, idempotency_key=idempotency_key)
        self._replay(idempotency_key)
        self._answer_error(idempotency_key, self.reversal_error)
        for rev in self.reversals:
            if rev['key'] == idempotency_key:
                return {'id': rev['id']}
        rev = {'id': f'trr_{next(self._n)}', 'transfer_id': transfer_id, 'amount': amount,
               'metadata': dict(metadata or {}), 'key': idempotency_key}
        self.reversals.append(rev)
        return {'id': rev['id']}

    def list_transfer_reversals(self, transfer_id):
        self._record('list_transfer_reversals', transfer_id=transfer_id)
        return [{'id': r['id'], 'amount': r['amount'], 'metadata': dict(r['metadata'])}
                for r in self.reversals if r['transfer_id'] == transfer_id]

    def refund_payment(self, payment_id, amount=None, *, idempotency_key=None, metadata=None):
        self._record('refund_payment', payment_id=payment_id, amount=amount, idempotency_key=idempotency_key)
        if self.fail_refund:
            raise RuntimeError('Stripe refund failed')
        self._replay(idempotency_key)
        self._answer_error(idempotency_key, self.refund_error)
        refund = self.refunds.get(idempotency_key)
        if refund is None:
            refund = {'id': f're_{idempotency_key}', 'amount': amount, 'currency': 'USD', 'status': 'succeeded',
                      'payment_intent': payment_id, 'metadata': dict(metadata or {})}
            self.refunds[idempotency_key] = refund
        self._answer_error(idempotency_key, self.refund_error_after_create)
        return {'id': refund['id'], 'status': refund['status']}

    def list_refunds(self, *, payment_intent):
        self._record('list_refunds', payment_intent=payment_intent)
        return [dict(r) for r in [*self.refunds.values(), *self.external_refunds]
                if r['payment_intent'] == payment_intent]

    def retrieve_refund(self, refund_id):
        for r in [*self.refunds.values(), *self.external_refunds]:
            if r['id'] == refund_id:
                return dict(r)
        raise RuntimeError(f'No such refund: {refund_id}')

    def fetch_status(self, payment_id):
        return {'id': payment_id, 'status': self.intents.get(payment_id, {}).get('status', 'unknown')}

    def place_hold(self, *, amount, currency, customer_id, payment_method_id, idempotency_key, metadata):
        self._record('place_hold', amount=amount, currency=currency, idempotency_key=idempotency_key)
        if self.fail_hold:
            raise RuntimeError('Your card was declined.')
        intent_id = f'pi_hold_{next(self._n)}'
        self.intents[intent_id] = {'id': intent_id, 'status': 'requires_capture'}
        return {'id': intent_id, 'status': 'requires_capture'}

    def capture_hold(self, intent_id, *, amount, idempotency_key):
        self._record('capture_hold', intent_id=intent_id, amount=amount, idempotency_key=idempotency_key)
        return {'id': intent_id, 'status': 'succeeded'}

    def create_connected_account(self, *, country, email, organization_id, idempotency_key, metadata=None):
        self._record('create_connected_account', country=country, email=email, organization_id=organization_id,
                     idempotency_key=idempotency_key, metadata=metadata)
        params = (country, email, organization_id, str(metadata))
        if idempotency_key in self.account_params and self.account_params[idempotency_key] != params:
            import stripe  # Stripe refuses a key reused with different parameters

            raise stripe.IdempotencyError('Keys for idempotent requests can only be used with the same parameters '
                                          'they were first used with.', http_status=400)
        self.account_params.setdefault(idempotency_key, params)
        if idempotency_key in self.account_keys:
            return {'id': self.account_keys[idempotency_key]}
        if self.account_error is not None:
            raise self.account_error
        account_id = f'acct_v2_{organization_id}_{next(self._n)}'
        self.account_keys[idempotency_key] = account_id
        self.accounts[account_id] = {'transfers': 'pending', 'payouts': 'pending', 'requirements_status': 'currently_due',
                                     'requirements_due': ['Bank account'], 'requirements_errors': False}
        if self.account_lost_response:
            import stripe

            self.account_lost_response = False
            raise stripe.APIConnectionError('Network error: read timeout')
        return {'id': account_id}

    def create_account_link(self, *, account_id, refresh_url, return_url, use_case='account_onboarding'):
        self._record('create_account_link', account_id=account_id, use_case=use_case)
        if self.account_link_error is not None:
            raise self.account_link_error
        return {'url': f'https://connect.stripe.test/{account_id}', 'expires_at': None}

    def retrieve_account(self, account_id):
        self._record('retrieve_account', account_id=account_id)
        if self.retrieve_account_error is not None:
            raise self.retrieve_account_error
        found = self.accounts.get(account_id)
        if found is None:  # Stripe returned nothing we recognise
            return {'id': account_id, 'transfers': None, 'payouts': None, 'requirements_status': None,
                    'requirements_due': [], 'requirements_errors': False}
        return {'id': account_id, **found}

    def close_account(self, account_id):
        self._record('close_account', account_id=account_id)
        self.closed_accounts.append(account_id)

    def retrieve_event_account_id(self, event_id):
        self._record('retrieve_event_account_id', event_id=event_id)
        return self.event_accounts.get(event_id)


def stripe_error(message='Stripe said no', status=400):
    """A definite Stripe error: Stripe answered (and saved the answer under the key)."""
    import stripe

    if status >= 500:
        return stripe.APIError(message, http_status=status)
    return stripe.InvalidRequestError(message, None, http_status=status)


class StripeMixin:
    """Patch the gateway for a TestCase: self.stripe is the FakeStripe."""

    stripe_kwargs = {}

    def setUp(self):
        super().setUp()
        self.stripe = FakeStripe(**self.stripe_kwargs)
        patcher = patch('payments.services._get_gateway_adapter', return_value=self.stripe)
        patcher.start()
        self.addCleanup(patcher.stop)


DOCUMENTS = {
    'kyc': ('id_document', 'ownership_document'),
    'licenses': ('front_image', 'back_image'),
    'policies': (None,),
    'booking-insurance': (None,),
}


def open_documents(client, kind: str, pk) -> None:
    """An admin opens every document of an item, as approving requires (adminops DocumentView)."""
    for field in DOCUMENTS[kind]:
        client.get(f'/api/{kind}/{pk}/document/' + (f'{field}/' if field else ''))
