from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0004_payment_payout_attempts_payment_payout_last_error_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="organizationpaymentsettings",
            name="stripe_charges_enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="organizationpaymentsettings",
            name="stripe_payouts_enabled",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="organizationpaymentsettings",
            name="stripe_details_submitted",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="organizationpaymentsettings",
            name="updated_at",
            field=models.DateTimeField(auto_now=True),
        ),
    ]
