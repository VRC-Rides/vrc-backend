from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('assets', '0006_backfill_vehicle_fields')]

    operations = [
        migrations.AddField('vehicle', 'approx_latitude',
                            models.DecimalField(blank=True, decimal_places=2, max_digits=5, null=True)),
        migrations.AddField('vehicle', 'approx_longitude',
                            models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True)),
        migrations.AddField('vehicle', 'location_key', models.CharField(blank=True, max_length=200)),
    ]
