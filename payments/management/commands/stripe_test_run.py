"""End-to-end run against Stripe TEST mode for one US and one Canadian owner.

    python manage.py stripe_test_run            # both countries
    python manage.py stripe_test_run --country CA

Refuses to start unless STRIPE_SECRET_KEY starts with sk_test_. Never prints keys or
client secrets. Uses the app's own services (booking, payment, refund, payout, dispute
handling), so it proves our code against real Stripe responses. Creates clearly
labelled test records (emails stripe-test-run+...@example.com). See STRIPE_TEST_RUN.md.
"""
import os
import time
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

TEST_PREFIX = 'sk_test_'

# Stripe test bank accounts that pay out successfully.
BANK = {
    'US': {'country': 'US', 'currency': 'usd', 'routing_number': '110000000', 'account_number': '000123456789'},
    'CA': {'country': 'CA', 'currency': 'cad', 'routing_number': '11000-000', 'account_number': '000123456789'},
}
ADDRESS = {
    'US': {'line1': 'address_full_match', 'city': 'Boise', 'state': 'ID', 'postal_code': '83702', 'country': 'US'},
    'CA': {'line1': 'address_full_match', 'city': 'Toronto', 'state': 'ON', 'postal_code': 'M5V 2T6',
           'country': 'CA'},
}


def require_test_key() -> str:
    """The only gate to Stripe in this command. Returns the key without printing it."""
    key = os.getenv('STRIPE_SECRET_KEY', '')
    if not key.startswith(TEST_PREFIX):
        raise CommandError('Refusing to run: STRIPE_SECRET_KEY must be a Stripe test key (sk_test_...). '
                           'This command never runs against live mode.')
    return key


class Command(BaseCommand):
    help = 'Run the booking, payment, refund, payout and dispute journey against Stripe test mode.'

    def add_arguments(self, parser):
        parser.add_argument('--country', choices=['US', 'CA'], action='append',
                            help='Owner country (repeatable). Default: US and CA.')
        parser.add_argument('--skip-connect', action='store_true',
                            help='No connected accounts (when the platform cannot create them yet): test the '
                                 'renter side only and report owner onboarding and payouts as not run.')
        parser.add_argument('--dispute-wait', type=int, default=90,
                            help='Seconds to wait for Stripe to open the test dispute.')

    def handle(self, *args, **opts):
        key = require_test_key()
        import stripe

        stripe.api_key = key
        self.stripe = stripe
        self.results = []
        self.run_id = timezone.now().strftime('%Y%m%d%H%M%S')
        self.admin = self._admin()
        self.skip_connect = opts['skip_connect']
        for country in opts['country'] or ['US', 'CA']:
            self._journey(country, dispute_wait=opts['dispute_wait'])
        if self.skip_connect:
            self.stdout.write('NOT RUN (--skip-connect): onboarding, refresh_connect_accounts, payout, '
                              'refund after payout, payout retry finding an existing transfer.')
        failed = [r for r in self.results if not r[2]]
        self.stdout.write('')
        self.stdout.write(f'Summary: {len(self.results) - len(failed)} passed, {len(failed)} failed.')
        if failed:
            raise CommandError('Some steps failed: ' + '; '.join(f'{c} {s}' for c, s, _, _ in failed))

    # ---- helpers -----------------------------------------------------------
    def step(self, country, name, ok, detail=''):
        self.results.append((country, name, bool(ok), detail))
        self.stdout.write(f"[{country}] {'PASS' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}")

    def _admin(self):
        from vrcrides.testing import make_user

        return make_user(f'stripe-test-run+{self.run_id}-admin@example.com', admin=True)

    def _people(self, country):
        from users.models import DriverLicense, ReviewStatus
        from vrcrides.testing import make_car, make_org, make_user

        owner = make_user(f'stripe-test-run+{self.run_id}-owner-{country.lower()}@example.com', country=country)
        org = make_org(owner, payouts=False, country=country)
        car = make_car(org, country=country, daily_rate='120.00', policy='flexible',
                       registration_number=f'STR-{self.run_id}-{country}')
        renter = make_user(f'stripe-test-run+{self.run_id}-renter-{country.lower()}@example.com', country='US')
        DriverLicense.objects.create(
            user=renter, legal_name='Test Renter', license_number=f'T{self.run_id[-7:]}{country}', issuing_country='US',
            issuing_region='ID', expiry_date=date.today() + timedelta(days=900), date_of_birth=date(1985, 4, 2),
            status=ReviewStatus.APPROVED, reviewed_by=self.admin, reviewed_at=timezone.now(),
        )
        return owner, org, car, renter

    def _onboard(self, country, org):
        """Test-mode connected account with Stripe's prefilled test identity and bank."""
        from payments.connect import apply_stripe_account_update

        account = self.stripe.Account.create(  # converted with .to_dict() below
            # Controller settings instead of the legacy `type`: no Stripe dashboard and the platform
            # collects requirements, so the test identity can be filled in through the API.
            controller={'stripe_dashboard': {'type': 'none'}, 'fees': {'payer': 'application'},
                        'losses': {'payments': 'application'}, 'requirement_collection': 'application'},
            country=country, email=f'stripe-test-run+{self.run_id}-{country.lower()}@example.com',
            capabilities={'card_payments': {'requested': True}, 'transfers': {'requested': True}},
            business_type='individual',
            business_profile={'mcc': '7512', 'product_description': 'Classic car rentals through VRC Rides'},
            individual={
                'first_name': 'Test', 'last_name': 'Owner', 'email': 'test-owner@example.com',
                'phone': '+14165550100' if country == 'CA' else '+12085550100',
                'dob': {'day': 1, 'month': 1, 'year': 1901}, 'address': ADDRESS[country],
                'id_number': '000000000',
                **({'ssn_last_4': '0000'} if country == 'US' else {}),
                **({'relationship': {'title': 'Owner'}} if country == 'CA' else {}),
            },
            external_account={'object': 'bank_account', **BANK[country]},
            tos_acceptance={'date': int(time.time()), 'ip': '127.0.0.1'},
            metadata={'organization_id': str(org.id), 'stripe_test_run': self.run_id},
        )
        settings_obj = org.payment_settings
        settings_obj.stripe_account_id = account['id']
        settings_obj.stripe_account_country = country
        settings_obj.save(update_fields=['stripe_account_id', 'stripe_account_country'])
        account = account.to_dict()
        for _ in range(30):  # capabilities turn active a few seconds after creation in test mode
            account = self.stripe.Account.retrieve(account['id']).to_dict()
            if (account.get('capabilities') or {}).get('transfers') == 'active' and account.get('payouts_enabled'):
                break
            time.sleep(2)
        apply_stripe_account_update(account=account)
        settings_obj.refresh_from_db()
        return settings_obj

    def _book(self, car, renter, start_days):
        from bookings.services import create_booking

        start = timezone.now() + timedelta(days=start_days)
        return create_booking(user=renter, vehicle=car, start_at=start, end_at=start + timedelta(days=2))

    def _pay(self, booking, renter, card):
        """Create the PaymentIntent through our service, confirm it with a Stripe test card,
        then let our reconciliation record the result (no webhook needed locally)."""
        from payments.services import create_booking_payment, sync_payment_with_gateway

        payment = create_booking_payment(booking=booking, customer=renter, idempotency_key=f'str-{booking.id}')
        intent = self._confirm(payment.transaction_id, card)
        return sync_payment_with_gateway(payment), intent

    def _confirm(self, intent_id, card):
        try:
            return self.stripe.PaymentIntent.confirm(intent_id, payment_method=card,
                                                     return_url='https://example.com/stripe-test-run').to_dict()
        except self.stripe.error.CardError as exc:
            return {'status': 'declined', 'code': exc.code}

    def _lost_transfer_retry(self, country, car, renter):
        from bookings.models import Booking
        from bookings.services import mark_completed
        from payments.models import Payment
        from payments.services import (_get_gateway_adapter, claim_payout, execute_payout, payout_amounts,
                                       refresh_settlement)

        booking = self._book(car, renter, start_days=40)
        payment, _ = self._pay(booking, renter, 'pm_card_visa')
        start = timezone.now() - timedelta(days=3)
        Booking.objects.filter(pk=booking.pk).update(start_at=start, end_at=start + timedelta(days=2))
        mark_completed(Booking.objects.get(pk=booking.pk))
        payment = Payment.objects.get(pk=payment.pk)
        refresh_settlement(payment)
        _, amount, currency = payout_amounts(payment)
        group = f'booking-{payment.booking_id}'
        # A transfer under a key the app would not reuse: only the lookup can find it.
        lost = _get_gateway_adapter(payment.gateway).transfer_to_host(
            organization=payment.organization, amount=amount, currency=currency,
            idempotency_key=f'stripe-test-run-lost-{self.run_id}-{payment.id}',
            source_transaction=payment.charge_id or None, transfer_group=group,
            metadata={'payment_id': str(payment.id), 'booking_id': str(payment.booking_id)},
        )
        Payment.objects.filter(pk=payment.pk).update(
            payout_status=Payment.PayoutStatus.FAILED, payout_attempts=1, payout_last_error='simulated lost response',
            payout_due_at=timezone.now() - timedelta(minutes=1),
        )
        payment = execute_payout(payment.pk) if claim_payout(payment.pk) else Payment.objects.get(pk=payment.pk)
        transfers = self.stripe.Transfer.list(transfer_group=group, limit=10).to_dict()['data']
        self.step(country, 'payout retry finds existing transfer',
                  payment.payout_status == Payment.PayoutStatus.PAID and payment.payout_reference == lost['id']
                  and len(transfers) == 1,
                  f'{len(transfers)} transfer(s) at Stripe; recorded {payment.transfer_amount} {payment.transfer_currency}')

    def _renter_side(self, country, car, renter, *, dispute_wait):
        from bookings.models import Booking
        from bookings.services import cancel_booking
        from payments.models import Dispute, Payment, Refund
        from payments.services import process_stripe_event, refresh_settlement, sync_payment_with_gateway

        booking = self._book(car, renter, start_days=10)
        self.step(country, 'book', booking.status == Booking.Status.AWAITING_PAYMENT,
                  f'booking {booking.id} {booking.total_amount} {booking.currency}')
        payment, intent = self._pay(booking, renter, 'pm_card_threeDSecure2Required')
        self.step(country, '3-D Secure required', intent['status'] == 'requires_action'
                  and payment.status == Payment.Status.PENDING, f"intent {intent['status']}; payment {payment.status}")
        declined = self._confirm(payment.transaction_id, 'pm_card_chargeDeclined')
        self.step(country, 'decline', declined['status'] == 'declined'
                  and Payment.objects.get(pk=payment.pk).status != Payment.Status.SUCCEEDED, str(declined.get('code')))
        self._confirm(payment.transaction_id, 'pm_card_visa')
        payment = sync_payment_with_gateway(Payment.objects.get(pk=payment.pk))
        booking.refresh_from_db()
        self.step(country, 'retry succeeds', payment.status == Payment.Status.SUCCEEDED
                  and booking.status == Booking.Status.CONFIRMED, f'booking {booking.status}')
        for _ in range(15):  # Stripe attaches the balance transaction a few seconds after the charge
            if refresh_settlement(payment):
                break
            time.sleep(2)
        payment.refresh_from_db()
        self.step(country, 'charge and settlement', bool(payment.settlement_currency),
                  f'charged {payment.amount} {payment.currency}; settled {payment.settlement_amount} '
                  f'{payment.settlement_currency} (rate {payment.exchange_rate or 1})')

        b2 = self._book(car, renter, start_days=20)
        p2, _ = self._pay(b2, renter, 'pm_card_visa')
        cancel_booking(b2, user=renter, reason='Stripe test run')
        refund = Refund.objects.filter(payment=p2).order_by('-id').first()
        self.step(country, 'cancel with refund', refund is not None and refund.status == Refund.Status.SUCCEEDED,
                  f'refund {getattr(refund, "amount", None)} {getattr(refund, "currency", "")} '
                  f'{getattr(refund, "stripe_refund_id", "")[:8]}...')

        b3 = self._book(car, renter, start_days=30)
        p3, _ = self._pay(b3, renter, 'pm_card_createDispute')
        dispute = None
        for _ in range(max(dispute_wait // 5, 1)):
            found = self.stripe.Dispute.list(payment_intent=p3.transaction_id, limit=1).to_dict()['data']
            if found:
                dispute = found[0]
                break
            time.sleep(5)
        if dispute is None:
            self.step(country, 'dispute', False, f'Stripe did not open a dispute within {dispute_wait}s')
            return
        with transaction.atomic():
            process_stripe_event({'id': f'evt_test_run_{dispute["id"]}', 'type': 'charge.dispute.created',
                                  'data': {'object': dispute}})
        p3.refresh_from_db()
        self.step(country, 'dispute', Dispute.objects.filter(stripe_dispute_id=dispute['id']).exists()
                  and p3.dispute_status == Payment.DisputeStatus.OPEN,
                  f"{dispute['reason']} {dispute['amount'] / 100:.2f} {dispute['currency'].upper()}; payout held")

    # ---- the journey -------------------------------------------------------
    def _journey(self, country, *, dispute_wait):
        from bookings.models import Booking
        from bookings.services import cancel_booking, mark_completed
        from payments.models import Dispute, Payment, Refund
        from payments.services import claim_payout, execute_payout, process_stripe_event

        owner, org, car, renter = self._people(country)
        if self.skip_connect:
            from payments.models import OrganizationPaymentSettings

            # Placeholder: lets the renter pay; no transfer is ever attempted in this mode.
            OrganizationPaymentSettings.objects.filter(organization=org).update(
                stripe_account_id=f'acct_placeholder_{self.run_id}', stripe_account_country=country,
                stripe_payouts_enabled=True, stripe_details_submitted=True, stripe_charges_enabled=True,
                stripe_transfers_active=True)
            return self._renter_side(country, car, renter, dispute_wait=dispute_wait)
        try:
            ps = self._onboard(country, org)
        except self.stripe.error.StripeError as exc:
            self.step(country, 'onboard', False, f'{type(exc).__name__}: {exc.user_message or exc.code}')
            return
        self.step(country, 'onboard', ps.payouts_ready,
                  f'{ps.stripe_account_id[:12]}... transfers_active={ps.stripe_transfers_active} '
                  f'payouts_enabled={ps.stripe_payouts_enabled}')
        if not ps.payouts_ready:
            return

        # refresh_connect_accounts re-reads readiness (capabilities.transfers) from Stripe.
        from payments.models import OrganizationPaymentSettings

        OrganizationPaymentSettings.objects.filter(pk=ps.pk).update(stripe_transfers_active=False)
        out = StringIO()
        call_command('refresh_connect_accounts', stdout=out)
        ps.refresh_from_db()
        self.step(country, 'refresh_connect_accounts', ps.stripe_transfers_active and ps.payouts_ready,
                  out.getvalue().strip().splitlines()[-1] if out.getvalue().strip() else '')

        # 1. Book and pay: 3-D Secure, then a decline, then a good card on the same PaymentIntent.
        booking = self._book(car, renter, start_days=10)
        self.step(country, 'book', booking.status == Booking.Status.AWAITING_PAYMENT,
                  f'booking {booking.id} {booking.total_amount} {booking.currency}')
        payment, intent = self._pay(booking, renter, 'pm_card_threeDSecure2Required')
        self.step(country, '3-D Secure required', intent['status'] == 'requires_action'
                  and payment.status == Payment.Status.PENDING,
                  f"intent {intent['status']}; payment stays {payment.status} until the customer authenticates")
        declined = self._confirm(payment.transaction_id, 'pm_card_chargeDeclined')
        payment = Payment.objects.get(pk=payment.pk)
        self.step(country, 'decline', declined['status'] == 'declined' and payment.status != Payment.Status.SUCCEEDED,
                  f"{declined.get('code')}; payment {payment.status}")
        self._confirm(payment.transaction_id, 'pm_card_visa')
        from payments.services import sync_payment_with_gateway

        payment = sync_payment_with_gateway(Payment.objects.get(pk=payment.pk))
        booking.refresh_from_db()
        self.step(country, 'retry succeeds', payment.status == Payment.Status.SUCCEEDED
                  and booking.status == Booking.Status.CONFIRMED,
                  f'payment {payment.amount} {payment.currency}, booking {booking.status}')

        # 2. Cancel with refund (flexible policy, 10 days out: full refund).
        b2 = self._book(car, renter, start_days=20)
        p2, _ = self._pay(b2, renter, 'pm_card_visa')
        cancel_booking(b2, user=renter, reason='Stripe test run')
        refund = Refund.objects.filter(payment=p2).order_by('-id').first()
        self.step(country, 'cancel with refund', refund is not None and refund.status == Refund.Status.SUCCEEDED,
                  f'refund {getattr(refund, "amount", None)} {getattr(refund, "status", "none")}')

        # 3. Complete the first trip and pay the owner out.
        start = timezone.now() - timedelta(days=3)
        Booking.objects.filter(pk=booking.pk).update(start_at=start, end_at=start + timedelta(days=2))
        mark_completed(Booking.objects.get(pk=booking.pk))
        Payment.objects.filter(pk=payment.pk).update(payout_due_at=timezone.now() - timedelta(minutes=1))
        claimed = claim_payout(payment.pk)
        payment = execute_payout(payment.pk) if claimed else Payment.objects.get(pk=payment.pk)
        detail = f'status {payment.payout_status} {payment.payout_hold_reason}'.strip()
        if payment.payout_reference:
            transfer = self.stripe.Transfer.retrieve(payment.payout_reference).to_dict()
            detail = (f"transfer {transfer['amount'] / 100:.2f} {transfer['currency'].upper()} "
                      f"(charged {payment.amount} {payment.currency}, settled {payment.settlement_currency})")
        self.step(country, 'payout', payment.payout_status == Payment.PayoutStatus.PAID, detail)

        # 3b. Refund after payout: the owner's share is reversed at Stripe, once.
        if payment.payout_reference:
            from payments.services import refund_payment

            refund_payment(payment=payment, amount=Decimal('50.00'), reason=Refund.Reason.ADMIN, actor=self.admin)
            refund = Refund.objects.filter(payment=payment).order_by('-id').first()
            transfer = self.stripe.Transfer.retrieve(payment.payout_reference).to_dict()
            reversed_at_stripe = Decimal(transfer['amount_reversed']) / 100
            self.step(country, 'refund after payout', refund.status == Refund.Status.SUCCEEDED and bool(
                refund.reversal_id) and reversed_at_stripe == refund.reversal_amount,
                f'refunded 50.00 {payment.currency}; owner transfer reversed {reversed_at_stripe:.2f} '
                f'{transfer["currency"].upper()}')

        # 3c. Payout retry that finds an existing transfer (Stripe made it, we never heard back).
        self._lost_transfer_retry(country, car, renter)

        # 4. Dispute: Stripe opens one automatically for this test card.
        b3 = self._book(car, renter, start_days=30)
        p3, _ = self._pay(b3, renter, 'pm_card_createDispute')
        dispute = None
        for _ in range(max(dispute_wait // 5, 1)):
            found = self.stripe.Dispute.list(payment_intent=p3.transaction_id, limit=1).to_dict()['data']
            if found:
                dispute = found[0]
                break
            time.sleep(5)
        if dispute is None:
            self.step(country, 'dispute', False, f'Stripe did not open a dispute within {dispute_wait}s')
            return
        with transaction.atomic():
            process_stripe_event({'id': f'evt_test_run_{dispute["id"]}', 'type': 'charge.dispute.created',
                                  'data': {'object': dispute}})
        p3.refresh_from_db()
        local = Dispute.objects.filter(stripe_dispute_id=dispute['id']).first()
        self.step(country, 'dispute', local is not None and p3.dispute_status == Payment.DisputeStatus.OPEN,
                  f"{dispute['reason']} {dispute['amount'] / 100:.2f} {dispute['currency'].upper()}; "
                  f'payout held={p3.payout_hold or p3.dispute_status == Payment.DisputeStatus.OPEN}')
