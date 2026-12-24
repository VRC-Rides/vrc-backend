"""Can the configured Stripe test key create owner accounts (US and CA)?

Creates one labelled Accounts v2 owner account per country with the app's exact settings
(Express dashboard, platform collects fees and carries losses, recipient transfers), reports
the result, then closes each account it created. Changes nothing in the app's database.
Refuses any key that is not a Stripe test secret key. Prints no secrets.
"""
import os
import uuid

from django.core.management.base import BaseCommand, CommandError

from payments import services

COUNTRIES = ('US', 'CA')
LABEL = {'purpose': 'stripe_connect_check'}


class Command(BaseCommand):
    help = 'Check that the Stripe test key can create (and closes) a US and a CA owner account.'

    def handle(self, *args, **options):
        if not os.getenv('STRIPE_SECRET_KEY', '').startswith('sk_test_'):
            raise CommandError('stripe_connect_check runs only with a Stripe test secret key (sk_test_...).')
        gateway = services._get_gateway_adapter('stripe')
        run = uuid.uuid4().hex[:10]
        refused = 0
        for country in COUNTRIES:
            try:
                account = gateway.create_connected_account(
                    country=country, email=f'connect-check+{country.lower()}@example.com',
                    organization_id=f'check-{run}', idempotency_key=f'connect-check-{run}-{country}', metadata=LABEL)
            except Exception as exc:  # noqa: BLE001 - report Stripe's answer
                refused += 1
                self.stdout.write(f'{country}: REFUSED code={getattr(exc, "code", None)} '
                                  f'request_id={getattr(exc, "request_id", None)} '
                                  f'status={getattr(exc, "http_status", None)}')
                self.stdout.write(f'  message: {getattr(exc, "user_message", None) or exc}')
                continue
            account_id = account['id']
            try:
                readiness = gateway.retrieve_account(account_id)
                detail = f"transfers={readiness.get('transfers')} payouts={readiness.get('payouts')}"
            except Exception as exc:  # noqa: BLE001
                detail = f'read failed ({type(exc).__name__})'
            try:
                gateway.close_account(account_id)
                closed = 'closed'
            except Exception as exc:  # noqa: BLE001
                closed = f'NOT CLOSED ({type(exc).__name__}): close {account_id} in the Dashboard'
            self.stdout.write(f'{country}: OK {account_id} {detail}, {closed}')
        self.stdout.write('Owner accounts: ' + ('REFUSED' if refused else 'accepted') + f' ({refused} refused).')
