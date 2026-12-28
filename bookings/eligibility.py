"""
Checks before the renter's card is held (trips/eligibility.py has the rules): license and insurance proof given,
age and license expiry fine on the dates. Approval of those documents is checked before the card is charged.
Returns human-readable blockers; empty means the card may be held.
"""


def payment_blockers(booking) -> list[str]:
    from trips.eligibility import hold_blockers

    return hold_blockers(booking)
