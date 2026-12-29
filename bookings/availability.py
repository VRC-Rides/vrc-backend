"""When a car can be picked up and returned.

- Pickup and return happen within the owner's pickup hours (car's local time, default 9 AM to 6 PM), in 15-minute
  steps.
- A gap of `turnaround_hours` (owner setting, default 2) stays free before and after every trip.
- Owner blocks take whole local days.
- Days are counted on the local clock: each started 24 hours is one day, and a clock change never adds a day
  (bookings.pricing.rental_days_local).

Used by the quote, checkout and booking endpoints, the availability calendar, and the "nearest free dates" and
"other cars" suggestions shown when the chosen time is taken.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from .models import Booking

STEP_MINUTES = 15
MAX_RANGE_DAYS = 180
SEARCH_DAYS = 120


class TimeError(ValueError):
    """A plain message for the person (times outside pickup hours, in the past...)."""


def tz_of(vehicle) -> ZoneInfo:
    return ZoneInfo(vehicle.timezone or 'UTC')


def local_dt(vehicle, day: date, at: time) -> datetime:
    """A wall-clock time on a day in the car's zone (fold=0: the first of a repeated hour)."""
    return datetime.combine(day, at, tzinfo=tz_of(vehicle))


def _clock(value: time) -> str:
    h = value.hour % 12 or 12
    return f'{h}:{value.minute:02d} {"AM" if value.hour < 12 else "PM"}'


def hours_text(vehicle) -> str:
    return f'{_clock(vehicle.pickup_hours_start)} to {_clock(vehicle.pickup_hours_end)}'


def default_time(vehicle) -> time:
    """The pickup/return time used when only dates are given: PICKUP_HOUR_LOCAL (10:00 AM) if inside the pickup
    hours, else their start (keeps the times of bookings made before times could be chosen)."""
    from django.conf import settings

    ten = time(settings.PICKUP_HOUR_LOCAL, 0)
    if vehicle.pickup_hours_start <= ten <= vehicle.pickup_hours_end:
        return ten
    return vehicle.pickup_hours_start


def parse_clock(text) -> time | None:
    if text in (None, ''):
        return None
    try:
        hh, mm = str(text).strip().split(':')[:2]
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        raise TimeError('Use a time like 10:00 or 14:30.') from None


def check_times(vehicle, start_at: datetime, end_at: datetime) -> None:
    """Pickup and return inside the owner's hours, on 15-minute steps, return after pickup."""
    if end_at <= start_at:
        raise TimeError('Return must be after pickup.')
    tz = tz_of(vehicle)
    for label, moment in (('Pickup', start_at), ('Return', end_at)):
        local = moment.astimezone(tz)
        clock = local.time().replace(tzinfo=None)
        if clock.minute % STEP_MINUTES or clock.second or clock.microsecond:
            raise TimeError(f'{label} time must be on the quarter hour (like 10:00 or 10:15).')
        if not (vehicle.pickup_hours_start <= clock <= vehicle.pickup_hours_end):
            raise TimeError(f'{label} must be between {hours_text(vehicle)} (the owner\'s pickup hours).')


def busy_intervals(vehicle, start: datetime, end: datetime, *, exclude_id=None) -> list[tuple[datetime, datetime]]:
    """Taken time between start and end: trips widened by the turnaround gap, and owner blocks (whole days)."""
    return busy_for_many([vehicle], start, end, exclude_id=exclude_id)[vehicle.pk]


def busy_for_many(vehicles, start: datetime, end: datetime, *, exclude_id=None) -> dict:
    """busy_intervals for several cars with two queries in all: {vehicle id: [(start, end), ...]}."""
    from .models import BlockedDate

    cars = {v.pk: v for v in vehicles}
    widest = timedelta(hours=max([v.turnaround_hours or 0 for v in cars.values()] or [0]))
    rows = Booking.objects.filter(vehicle_id__in=cars, status__in=Booking.HOLDING_STATUSES,
                                  start_at__lt=end + widest, end_at__gt=start - widest)
    if exclude_id:
        rows = rows.exclude(pk=exclude_id)
    busy = {pk: [] for pk in cars}
    for vid, s, e in rows.values_list('vehicle_id', 'start_at', 'end_at'):
        gap = timedelta(hours=cars[vid].turnaround_hours or 0)
        busy[vid].append((s - gap, e + gap))
    # Blocks are local dates; a day either side covers every time zone.
    first, last = (start - timedelta(days=1)).date(), (end + timedelta(days=1)).date()
    for vid, d1, d2 in BlockedDate.objects.filter(vehicle_id__in=cars, start_date__lte=last,
                                                  end_date__gte=first).values_list('vehicle_id', 'start_date',
                                                                                    'end_date'):
        tz = tz_of(cars[vid])
        busy[vid].append((datetime.combine(d1, time.min, tzinfo=tz),
                          datetime.combine(d2 + timedelta(days=1), time.min, tzinfo=tz)))
    return {pk: _merge(items) for pk, items in busy.items()}


def _overlaps(busy, start_at, end_at) -> bool:
    return any(s < end_at and e > start_at for s, e in busy)


def free_given(vehicle, busy, start_at, end_at, now) -> bool:
    """is_free with the car's busy time already loaded."""
    if start_at <= now:
        return False
    try:
        check_times(vehicle, start_at, end_at)
    except TimeError:
        return False
    return not _overlaps(busy, start_at, end_at)


def _merge(intervals):
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def conflicts(vehicle, start_at: datetime, end_at: datetime, *, exclude_id=None) -> bool:
    """True when [start_at, end_at] touches another trip's time plus its turnaround gap, or an owner block."""
    return _overlaps(busy_intervals(vehicle, start_at, end_at, exclude_id=exclude_id), start_at, end_at)


def is_free(vehicle, start_at, end_at, *, now=None) -> bool:
    now = now or timezone.now()
    if start_at <= now:
        return False
    return free_given(vehicle, busy_intervals(vehicle, start_at, end_at), start_at, end_at, now)


def day_states(vehicle, first: date, last: date) -> tuple[list, dict]:
    """(busy, {date: 'taken' | 'partial' | 'closed'}) for the calendar. A free day is left out. 'taken': booked or
    blocked, no pickup or return possible. 'closed': today after its pickup hours (not booked, just over)."""
    tz = tz_of(vehicle)
    start = datetime.combine(first, time.min, tzinfo=tz)
    end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=tz)
    busy = busy_intervals(vehicle, start, end)
    now = timezone.now()
    states = {}
    day = first
    while day <= last:
        open_at = local_dt(vehicle, day, vehicle.pickup_hours_start)
        close_at = local_dt(vehicle, day, vehicle.pickup_hours_end)
        free_from = max(open_at, now)
        covered = [(max(s, free_from), min(e, close_at)) for s, e in busy if s < close_at and e > free_from]
        if free_from >= close_at:
            states[day.isoformat()] = 'closed'
        elif covered:
            total = sum((e - s).total_seconds() for s, e in _merge(covered))
            states[day.isoformat()] = 'taken' if total >= (close_at - free_from).total_seconds() else 'partial'
        day += timedelta(days=1)
    return busy, states


def _shifted(vehicle, start_at, end_at, days: int):
    """The same local times, `days` later (or earlier)."""
    tz = tz_of(vehicle)
    s, e = start_at.astimezone(tz), end_at.astimezone(tz)
    return (local_dt(vehicle, s.date() + timedelta(days=days), s.time().replace(tzinfo=None)),
            local_dt(vehicle, e.date() + timedelta(days=days), e.time().replace(tzinfo=None)))


def nearest_windows(vehicle, start_at, end_at) -> list[dict]:
    """The closest free windows of the same length and times: at most one before and one after."""
    from .services import local_day

    now = timezone.now()
    reach = timedelta(days=SEARCH_DAYS + 1)
    busy = busy_intervals(vehicle, max(now, start_at - reach), end_at + reach)  # read once, tested in memory
    found = []
    for when, step in (('before', -1), ('after', 1)):
        for n in range(1, SEARCH_DAYS + 1):
            s, e = _shifted(vehicle, start_at, end_at, step * n)
            if when == 'before' and s <= now:
                break
            if free_given(vehicle, busy, s, e, now):
                tz = tz_of(vehicle)
                ls, le = s.astimezone(tz), e.astimezone(tz)
                found.append({
                    'when': when,
                    'start_date': ls.date().isoformat(), 'start_time': ls.strftime('%H:%M'),
                    'end_date': le.date().isoformat(), 'end_time': le.strftime('%H:%M'),
                    'text': f'{local_day(vehicle, s)} to {local_day(vehicle, e)}',
                })
                break
    return found


def free_alternatives(vehicle, start_at, end_at, *, limit=6, candidates=60) -> list:
    """Other public cars free for exactly these times, nearest to this car first (each gets `distance_km` and
    `quote_total`)."""
    from assets.models import Vehicle
    from assets.listing import publicly_listed
    from vrcrides.geocoding import haversine_km

    from .pricing import PricingError, compute_quote

    rows = list(publicly_listed(Vehicle.objects.all()).exclude(pk=vehicle.pk)
                .filter(country=vehicle.country, daily_rate__isnull=False)
                .select_related('organization', 'organization__owner').prefetch_related('images', 'addons'))
    here = (float(vehicle.approx_latitude), float(vehicle.approx_longitude)) \
        if vehicle.approx_latitude is not None else None

    def km(car):
        if here and car.approx_latitude is not None:
            return haversine_km(*here, float(car.approx_latitude), float(car.approx_longitude))
        return None

    scored = sorted(((km(c), c) for c in rows), key=lambda x: (x[0] is None, x[0] or 0, -x[1].id))
    out = []
    now = timezone.now()
    nearest = [car for _, car in scored[:candidates]]
    busy = busy_for_many(nearest, start_at, end_at) if nearest else {}
    for distance, car in scored[:candidates]:
        # publicly_listed already applies every listing check (assets.listing.listing_checklist).
        if not free_given(car, busy[car.pk], start_at, end_at, now):
            continue
        try:
            quote = compute_quote(vehicle=car, start_at=start_at, end_at=end_at)
        except PricingError:
            continue
        if quote.days < car.min_days:
            continue
        car.distance_km = distance
        car.quote_total = quote.total
        out.append(car)
        if len(out) >= limit:
            break
    return out
