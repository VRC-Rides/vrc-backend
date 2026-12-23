"""
Checks a renter must pass before paying (filled in by the trust phase):
identity/licence for self-drive cars and insurance proof. Returns a list of
human-readable blockers; empty means the renter may pay.
"""


def payment_blockers(booking) -> list[str]:
    from trips.eligibility import renter_blockers

    return renter_blockers(booking)
