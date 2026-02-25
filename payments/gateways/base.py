from abc import ABC, abstractmethod
from decimal import Decimal


class PaymentGateway(ABC):
    """Gateway-agnostic payment contract for multi-country processing."""

    @abstractmethod
    def charge_customer(self, amount: Decimal, currency: str, metadata: dict) -> dict:
        raise NotImplementedError

    @abstractmethod
    def transfer_to_host(self, organization, amount: Decimal, currency: str) -> dict:
        raise NotImplementedError

    @abstractmethod
    def refund_payment(self, payment_id: str, amount: Decimal | None = None) -> dict:
        raise NotImplementedError

    @abstractmethod
    def fetch_status(self, payment_id: str) -> dict:
        raise NotImplementedError
