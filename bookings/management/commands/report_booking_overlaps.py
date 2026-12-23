"""List bookings that hold the same car over overlapping times (never changes data)."""

from django.core.management.base import BaseCommand
from django.db import connection

SQL = """
SELECT a.vehicle_id, a.id, a.status, a.start_at, a.end_at, b.id, b.status, b.start_at, b.end_at
FROM bookings_booking a
JOIN bookings_booking b
  ON a.vehicle_id = b.vehicle_id AND a.id < b.id
 AND tstzrange(a.start_at, a.end_at) && tstzrange(b.start_at, b.end_at)
WHERE a.status = ANY(%s) AND b.status = ANY(%s)
ORDER BY a.vehicle_id, a.id
"""
HOLDING = ['created', 'requested', 'awaiting_payment', 'confirmed', 'in_progress']


class Command(BaseCommand):
    help = 'Report overlapping bookings that would violate the no-double-booking constraint.'

    def handle(self, *args, **options):
        with connection.cursor() as cursor:
            cursor.execute(SQL, [HOLDING, HOLDING])
            rows = cursor.fetchall()
        if not rows:
            self.stdout.write(self.style.SUCCESS('No overlapping bookings.'))
            return
        for row in rows:
            v, a, sa, a1, a2, b, sb, b1, b2 = row
            self.stdout.write(f'vehicle {v}: #{a} [{sa}] {a1}..{a2}  overlaps  #{b} [{sb}] {b1}..{b2}')
        self.stdout.write(self.style.WARNING(f'{len(rows)} overlapping pair(s). Cancel or move one of each.'))
