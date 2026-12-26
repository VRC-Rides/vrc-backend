from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('assets', '0008_fill_missing_locations')]

    operations = [
        migrations.AddField(
            model_name='vehicleimage',
            name='versions',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
