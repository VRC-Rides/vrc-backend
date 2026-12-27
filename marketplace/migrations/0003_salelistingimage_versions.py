from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('marketplace', '0002_offer_status_label')]

    operations = [
        migrations.AddField(
            model_name='salelistingimage',
            name='versions',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
