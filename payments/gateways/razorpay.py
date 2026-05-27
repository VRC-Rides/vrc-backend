import os
from decimal import Decimal

from .base import PaymentGateway


class RazorpayGateway(PaymentGateway):
    """
    Razorpay adapter for India flows.

    Charge is created as an order, and payout is triggered to the organization's
    linked Razorpay account after platform commission deduction.
    """

    def __init__(self) -> None:
        import razorpay

        self._client = razorpay.Client(
            auth=(os.getenv("RAZORPAY_KEY_ID", ""), os.getenv("RAZORPAY_KEY_SECRET", ""))
        )

    def charge_customer(self, amount: Decimal, currency: str, metadata: dict) -> dict:
        # Create a Razorpay order. The frontend opens Razorpay Checkout with this
        # order_id + the publishable key_id; the customer authorizes payment in the
        # Razorpay modal. The booking is moved to CONFIRMED only after the
        # payment.captured webhook (status="created" keeps the Payment in PENDING).
        order = self._client.order.create(
            {
                "amount": int(amount * 100),
                "currency": currency.upper(),
                "receipt": str(metadata.get("booking_id", "")),
                "notes": metadata,
            }
        )
        return {
            "id": order["id"],
            "status": "created",
            "order_id": order["id"],
            "key_id": os.getenv("RAZORPAY_KEY_ID", ""),
            "amount": int(amount * 100),
            "currency": currency.upper(),
        }

    def transfer_to_host(self, organization, amount: Decimal, currency: str) -> dict:
        payout = self._client.payout.create(
            {
                "account_number": os.getenv("RAZORPAY_ACCOUNT_NUMBER", ""),
                "fund_account_id": organization.payment_settings.razorpay_account_id,
                "amount": int(amount * 100),
                "currency": currency.upper(),
                "mode": "IMPS",
                "purpose": "payout",
                "queue_if_low_balance": True,
                "narration": "Vehicle booking host payout",
            }
        )
        return {"id": payout["id"], "status": payout.get("status", "queued")}

    def refund_payment(self, payment_id: str, amount: Decimal | None = None) -> dict:
        params = {}
        if amount is not None:
            params["amount"] = int(amount * 100)
        refund = self._client.payment.refund(payment_id, params)
        return {"id": refund["id"], "status": refund.get("status", "processed")}

    def fetch_status(self, payment_id: str) -> dict:
        payment = self._client.payment.fetch(payment_id)
        return {"id": payment["id"], "status": payment.get("status", "unknown")}
