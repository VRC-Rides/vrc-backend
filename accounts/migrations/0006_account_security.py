from datetime import timedelta

from django.db import migrations, models
from django.utils import timezone


def grandfather_existing_accounts(apps, schema_editor):
    """Accounts that existed before email verification keep full access for 30 days."""
    User = apps.get_model('accounts', 'User')
    User.objects.filter(email_verified_at__isnull=True).update(
        email_verification_deadline=timezone.now() + timedelta(days=30)
    )


class Migration(migrations.Migration):
    dependencies = [('accounts', '0005_single_member_role')]

    operations = [
        migrations.AddField('user', 'session_version', models.PositiveIntegerField(default=0)),
        migrations.AddField('user', 'email_verified_at', models.DateTimeField(blank=True, null=True)),
        migrations.AddField('user', 'email_verification_deadline', models.DateTimeField(blank=True, null=True)),
        migrations.AddField('user', 'deleted_at', models.DateTimeField(blank=True, null=True)),
        migrations.RunPython(grandfather_existing_accounts, migrations.RunPython.noop),
    ]
