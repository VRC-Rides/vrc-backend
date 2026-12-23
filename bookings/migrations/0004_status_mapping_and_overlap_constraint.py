"""
Map legacy booking rows to the new lifecycle, snapshot their prices, then add the
database guarantees:

* legacy `created` -> `awaiting_payment` with a payment window from created_at
  (old unpaid rows expire on the first sweep; a still-pending payment is cancelled
  at the gateway first, see bookings.tasks.expire_bookings).
* price snapshot: subtotal = total_amount; currency from the car (USD default).
* btree_gist + an exclusion constraint so two bookings that hold the car can never
  overlap. If existing rows already overlap, the migration stops and lists them
  (it never deletes or edits them). Resolve with:
      python manage.py report_booking_overlaps
"""

from datetime import timedelta
from decimal import Decimal

import django.contrib.postgres.constraints
import django.contrib.postgres.fields.ranges
from django.contrib.postgres.operations import BtreeGistExtension
from django.db import migrations, models

import bookings.models

HOLDING = ['requested', 'awaiting_payment', 'confirmed', 'in_progress']

OVERLAP_SQL = """
SELECT a.id, b.id, a.vehicle_id
FROM bookings_booking a
JOIN bookings_booking b
  ON a.vehicle_id = b.vehicle_id AND a.id < b.id
 AND tstzrange(a.start_at, a.end_at) && tstzrange(b.start_at, b.end_at)
WHERE a.status = ANY(%s) AND b.status = ANY(%s)
ORDER BY a.vehicle_id, a.id
"""


def forwards(apps, schema_editor):
    Booking = apps.get_model('bookings', 'Booking')
    for booking in Booking.objects.select_related('vehicle').iterator():
        changed = []
        if booking.status == 'created':
            booking.status = 'awaiting_payment'
            booking.expires_at = booking.created_at + timedelta(minutes=60)
            changed += ['status', 'expires_at']
        if booking.subtotal == 0 and booking.total_amount:
            seconds = max(0, (booking.end_at - booking.start_at).total_seconds())
            days = max(1, -(-int(seconds) // 86400))
            booking.days = days
            booking.subtotal = booking.total_amount
            booking.daily_rate = (Decimal(booking.total_amount) / days).quantize(Decimal('0.01'))
            booking.currency = getattr(booking.vehicle, 'currency', None) or 'USD'
            booking.timezone = getattr(booking.vehicle, 'timezone', None) or 'UTC'
            changed += ['days', 'subtotal', 'daily_rate', 'currency', 'timezone']
        if booking.status == 'confirmed' and booking.confirmed_at is None:
            booking.confirmed_at = booking.created_at
            changed.append('confirmed_at')
        if changed:
            booking.save(update_fields=changed)

    bad = list(
        Booking.objects.filter(end_at__lte=models.F('start_at')).values_list('id', flat=True)[:50]
    )
    if bad:
        raise RuntimeError(
            f'Bookings with end_at <= start_at must be fixed before migrating: {bad}'
        )

    with schema_editor.connection.cursor() as cursor:
        cursor.execute(OVERLAP_SQL, [HOLDING, HOLDING])
        rows = cursor.fetchall()
    if rows:
        listing = ', '.join(f'vehicle {v}: bookings {a} & {b}' for a, b, v in rows[:50])
        raise RuntimeError(
            'Existing bookings overlap and would violate the no-double-booking constraint. '
            'Nothing was changed or deleted. Cancel or move one booking of each pair, then '
            f're-run migrate. Overlaps: {listing}'
        )


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ('bookings', '0003_blockeddate_bookingevent_booking_accepted_at_and_more'),
        ('assets', '0006_backfill_vehicle_fields'),
    ]

    operations = [
        BtreeGistExtension(),
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='booking',
            constraint=django.contrib.postgres.constraints.ExclusionConstraint(
                condition=models.Q(('status__in', HOLDING)),
                expressions=[
                    (
                        bookings.models.TsTzRange(
                            'start_at', 'end_at', django.contrib.postgres.fields.ranges.RangeBoundary()
                        ),
                        '&&',
                    ),
                    ('vehicle', '='),
                ],
                name='booking_no_overlap_for_holding_statuses',
            ),
        ),
        migrations.AddConstraint(
            model_name='booking',
            constraint=models.CheckConstraint(
                condition=models.Q(('end_at__gt', models.F('start_at'))), name='booking_end_after_start'
            ),
        ),
    ]
