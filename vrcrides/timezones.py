"""Plain names for the time zones of US and Canadian cars: "Mountain time", never "America/Boise"."""

from zoneinfo import ZoneInfo

from django.utils import timezone

# Standard UTC offsets (hours) of the North American zones, mapped to the words people use.
_BY_OFFSET = {-3.5: 'Newfoundland', -4: 'Atlantic', -5: 'Eastern', -6: 'Central', -7: 'Mountain', -8: 'Pacific',
              -9: 'Alaska', -10: 'Hawaii'}
# Zones whose January offset alone would mislead (no daylight saving, or a different neighbour).
_EXCEPTIONS = {'America/Regina': 'Central', 'America/Swift_Current': 'Central', 'America/Phoenix': 'Mountain',
               'America/Creston': 'Mountain', 'America/Whitehorse': 'Mountain', 'America/Dawson': 'Mountain',
               'Pacific/Honolulu': 'Hawaii', 'America/Adak': 'Hawaii-Aleutian', 'UTC': 'UTC', 'Etc/UTC': 'UTC'}


def timezone_label(zone: str | None) -> str:
    """'America/Boise' -> 'Mountain time'. Unknown zones fall back to the city name ('Paris time')."""
    zone = (zone or 'UTC').strip()
    if zone in _EXCEPTIONS:
        name = _EXCEPTIONS[zone]
        return 'UTC' if name == 'UTC' else f'{name} time'
    try:
        tz = ZoneInfo(zone)
    except Exception:  # noqa: BLE001 - an unknown name never breaks a page
        return 'local time'
    january = timezone.datetime(timezone.now().year, 1, 15, 12, tzinfo=tz)
    offset = january.utcoffset().total_seconds() / 3600
    name = _BY_OFFSET.get(offset) if zone.startswith(('America/', 'Canada/', 'US/', 'Pacific/Honolulu')) else None
    if name:
        return f'{name} time'
    return f"{zone.rsplit('/', 1)[-1].replace('_', ' ')} time"
