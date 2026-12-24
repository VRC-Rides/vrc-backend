"""Re-read every owner's Stripe account (Accounts v2: transfers, payouts, requirements) and store
it. Any time account state looks out of date. Prints no secrets."""

from django.core.management.base import BaseCommand

from payments.connect import refresh_connect_accounts


class Command(BaseCommand):
    help = "Refresh owners' Stripe Connect account state from Stripe."

    def handle(self, *args, **options):
        counts = refresh_connect_accounts()
        self.stdout.write(f"Ready: {counts['ready']}. Not ready: {counts['not_ready']}. Failed: {counts['failed']}.")
