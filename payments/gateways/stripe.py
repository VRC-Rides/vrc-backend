import os
from decimal import Decimal

from .base import PaymentGateway


class StripeGateway(PaymentGateway):
    """
    Stripe Connect adapter.

    The platform charge is collected first, then a transfer is sent to the host
    organization's connected account (minus platform commission already withheld).
    """

    def __init__(self) -> None:
        import stripe

        self._stripe = stripe
        self._stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "")

    def charge_customer(self, amount: Decimal, currency: str, metadata: dict) -> dict:
        intent = self._stripe.PaymentIntent.create(
            amount=int(amount * 100),
            currency=currency.lower(),
            metadata=metadata,
            confirm=True,
            automatic_payment_methods={"enabled": True},
        )
        return {"id": intent["id"], "status": intent["status"]}

    def transfer_to_host(self, organization, amount: Decimal, currency: str) -> dict:
        account_id = organization.payment_settings.stripe_account_id
        transfer = self._stripe.Transfer.create(
            amount=int(amount * 100),
            currency=currency.lower(),
            destination=account_id,
            metadata={"organization_id": str(organization.id)},
        )
        return {"id": transfer["id"], "status": "succeeded"}

    def refund_payment(self, payment_id: str, amount: Decimal | None = None) -> dict:
        params = {"payment_intent": payment_id}
        if amount is not None:
            params["amount"] = int(amount * 100)
        refund = self._stripe.Refund.create(**params)
        return {"id": refund["id"], "status": refund["status"]}

    def fetch_status(self, payment_id: str) -> dict:
        intent = self._stripe.PaymentIntent.retrieve(payment_id)
        return {"id": intent["id"], "status": intent["status"]}
