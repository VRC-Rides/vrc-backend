"""
One account can rent, buy and list. Legacy `customer` and `host_staff` users become
`member`; their access is unchanged because owner access always came from
organization membership, which is kept. Organizations get the owner's country
(US or CA; anything else, e.g. legacy India rows, stays as-is and cannot onboard
payouts).
"""

from django.db import migrations


def forwards(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    User.objects.filter(role__in=['customer', 'host_staff']).update(role='member')
    Organization = apps.get_model('organizations', 'Organization')
    for org in Organization.objects.select_related('owner').all().iterator():
        country = getattr(org.owner, 'country', None) or 'US'
        if org.country != country:
            org.country = country
            org.save(update_fields=['country'])


def backwards(apps, schema_editor):
    # Best-effort: members who belong to an organization were hosts.
    User = apps.get_model('accounts', 'User')
    OrganizationMember = apps.get_model('organizations', 'OrganizationMember')
    host_ids = OrganizationMember.objects.values_list('user_id', flat=True)
    User.objects.filter(role='member', id__in=host_ids).update(role='host_staff')
    User.objects.filter(role='member').update(role='customer')


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0004_user_stripe_customer_id_alter_user_country_and_more'),
        ('organizations', '0002_organization_country_organization_is_personal'),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
