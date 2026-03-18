from django.contrib import admin

from .models import Package, Vehicle, VehicleImage

admin.site.register(Vehicle)
admin.site.register(Package)


@admin.register(VehicleImage)
class VehicleImageAdmin(admin.ModelAdmin):
    list_display = ('id', 'vehicle', 'position', 'created_at')
