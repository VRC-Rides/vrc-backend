from django.contrib import admin

from .models import Package, Vehicle

admin.site.register(Vehicle)
admin.site.register(Package)
