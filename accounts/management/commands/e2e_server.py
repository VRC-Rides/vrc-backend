"""
API server for browser end-to-end tests (Playwright): the normal app, with Stripe
replaced by the in-memory FakeStripe from vrcrides.testing. Every PaymentIntent
reports the card as held ("requires_capture") when checked, as if the test card was accepted.

Dev/QA only: refuses unless DEBUG=True and E2E_FAKE_STRIPE=1. No Stripe call
leaves the process, so no keys are needed.
"""

import os
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Run the API with a fake Stripe gateway for browser end-to-end tests (dev only).'

    def add_arguments(self, parser):
        parser.add_argument('addrport', nargs='?', default='0.0.0.0:8000')

    def handle(self, *args, **options):
        if not settings.DEBUG or os.getenv('E2E_FAKE_STRIPE') != '1':
            raise CommandError('e2e_server runs only with DEBUG=True and E2E_FAKE_STRIPE=1.')
        from vrcrides.testing import FakeStripe

        class AcceptingStripe(FakeStripe):
            def retrieve_intent(self, intent_id):
                intent = super().retrieve_intent(intent_id)
                if intent.get('status') == 'requires_payment_method':
                    # The card step succeeds: a held card (manual capture) waits for approval like at Stripe.
                    done = 'requires_capture' if intent.get('capture_method') == 'manual' else 'succeeded'
                    intent['status'] = done
                    self.set_status(intent_id, done)
                return intent

        # Emails stay in memory and are readable at /__e2e__/outbox/ (see vrcrides/e2e_urls.py).
        settings.EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
        settings.ROOT_URLCONF = 'vrcrides.e2e_urls'
        fake = AcceptingStripe()
        with patch('payments.services._get_gateway_adapter', return_value=fake):
            self.stdout.write(self.style.WARNING('E2E server: Stripe is FAKE (no real charges).'))
            call_command('runserver', options['addrport'], use_reloader=False)
