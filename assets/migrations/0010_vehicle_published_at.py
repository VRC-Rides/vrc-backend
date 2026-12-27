from django.db import migrations, models
from django.utils import timezone


def mark_live_cars_published(apps, schema_editor):
    Vehicle = apps.get_model('assets', 'Vehicle')
    Vehicle.objects.filter(is_active=True, published_at__isnull=True).update(published_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [('assets', '0009_vehicleimage_versions')]

    operations = [
        migrations.AddField(
            model_name='vehicle',
            name='published_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(mark_live_cars_published, migrations.RunPython.noop),
    ]
