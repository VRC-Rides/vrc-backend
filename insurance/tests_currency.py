"""A policy shows its currency, so a Canadian policy is not read as US dollars."""
from rest_framework.test import APITestCase

from insurance.models import InsurancePolicy
from vrcrides.testing import make_user, owner_with_car


class PolicyCurrencyTests(APITestCase):
    def test_policy_currency_follows_the_cars_country(self):
        admin = make_user(admin=True)
        for country, expected in (('CA', 'CAD'), ('US', 'USD')):
            owner_with_car(country=country)
        self.client.force_authenticate(admin)
        data = self.client.get('/api/policies/', {'scope': 'all'}).data
        rows = data['results'] if isinstance(data, dict) else data
        by_country = {InsurancePolicy.objects.get(pk=r['id']).vehicle.country: r['currency'] for r in rows}
        self.assertEqual(by_country, {'CA': 'CAD', 'US': 'USD'})

    def test_garage_wide_policy_uses_the_garage_country(self):
        owner, org, _car = owner_with_car(country='CA')
        InsurancePolicy.objects.create(
            organization=org, policy_number='GARAGE-1', provider_name='Test', coverage_amount=5000,
            active_from='2026-01-01', active_to='2027-01-01')
        self.client.force_authenticate(owner)
        data = self.client.get('/api/policies/').data
        rows = data['results'] if isinstance(data, dict) else data
        garage = next(r for r in rows if r['policy_number'] == 'GARAGE-1')
        self.assertEqual(garage['currency'], 'CAD')
