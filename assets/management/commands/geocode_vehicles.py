"""Compute approximate coordinates for cars that have none (or all with --all)."""

from django.core.management.base import BaseCommand

from assets.geo_tasks import locate_vehicle
from assets.models import Vehicle


class Command(BaseCommand):
    help = 'Fill approximate map coordinates for cars (city/postcode level, never the street address).'

    def add_arguments(self, parser):
        parser.add_argument('--all', action='store_true', help='Recompute every car, not only those missing.')

    def handle(self, *args, all=False, **options):
        cars = Vehicle.objects.all() if all else Vehicle.objects.filter(approx_latitude__isnull=True)
        located = missing = 0
        for pk in cars.values_list('pk', flat=True):
            if locate_vehicle(pk, force=True):
                located += 1
            else:
                missing += 1
        self.stdout.write(f'Located {located} cars; {missing} could not be placed (not on the map).')
