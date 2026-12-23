"""Re-read every owner's Stripe Connect account and apply it (payouts, details,
transfers capability). Run once after deploying the `stripe_transfers_active`
field, and any time account state looks out of date. Prints no secrets."""

from django.core.management.base import BaseCommand
from django.db import transaction

from payments.connect import apply_stripe_account_update
from payments.models import OrganizationPaymentSettings
from payments.services import _get_gateway_adapter


class Command(BaseCommand):
    help = "Refresh owners' Stripe Connect account state from Stripe."

    def handle(self, *args, **options):
        adapter = _get_gateway_adapter()
        ready = not_ready = failed = 0
        for settings_obj in OrganizationPaymentSettings.objects.exclude(stripe_account_id=''):
            try:
                account = adapter.retrieve_account(settings_obj.stripe_account_id)
                with transaction.atomic():
                    updated = apply_stripe_account_update(account=account)
            except Exception as exc:  # noqa: BLE001 - report and continue
                failed += 1
                self.stderr.write(f'Organization {settings_obj.organization_id}: {type(exc).__name__}')
                continue
            if updated and updated.payouts_ready:
                ready += 1
            else:
                not_ready += 1
        self.stdout.write(f'Ready: {ready}. Not ready: {not_ready}. Failed: {failed}.')
