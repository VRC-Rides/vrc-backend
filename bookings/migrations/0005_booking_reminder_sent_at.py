from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('bookings', '0004_status_mapping_and_overlap_constraint')]

    operations = [
        migrations.AddField('booking', 'reminder_sent_at', models.DateTimeField(blank=True, null=True)),
    ]
