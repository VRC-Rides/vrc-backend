from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .services import _get_gateway_adapter
from .models import Payment


def _update_payout_state(payment_id: str, **fields) -> None:
    Payment.objects.filter(id=payment_id).update(updated_at=timezone.now(), **fields)


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 5},
)
def process_host_payout(self, payment_id: str) -> None:
    """
    Async payout worker with idempotent checks.
    Retries transient gateway/network failures safely.
    """
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(id=payment_id)

        if payment.payout_status == Payment.PayoutStatus.PAID:
            return
        if payment.status != Payment.Status.SUCCEEDED or not payment.gateway or not payment.organization:
            return

        payment.payout_status = Payment.PayoutStatus.PROCESSING
        payment.payout_attempts += 1
        payment.save(update_fields=["payout_status", "payout_attempts", "updated_at"])

    # Gateway call and PAID update run outside the first atomic so that on failure
    # we can persist FAILED in a separate committed transaction (see except block).
    payout_attempted = True
    try:
        adapter = _get_gateway_adapter(payment.gateway)
        payout = adapter.transfer_to_host(
            organization=payment.organization,
            amount=payment.host_payout_amount,
            currency=payment.currency,
        )
        with transaction.atomic():
            _update_payout_state(
                payment.id,
                payout_status=Payment.PayoutStatus.PAID,
                payout_reference=payout.get("id", ""),
                payout_last_error="",
            )
    except Exception as exc:
        # Persist FAILED in its own transaction so it commits even when we re-raise.
        # If this were inside the first atomic(), the rollback on raise would undo it.
        if payout_attempted:
            with transaction.atomic():
                _update_payout_state(
                    payment_id,
                    payout_status=Payment.PayoutStatus.FAILED,
                    payout_last_error=str(exc),
                )
        raise
