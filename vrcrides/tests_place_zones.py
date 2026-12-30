"""Email approval round: a car's time zone comes from its own place, for every US and Canadian zone, including
states and provinces with two zones, Arizona and Newfoundland."""

from datetime import datetime, timezone as dt_tz
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from bookings.services import local_time_text
from vrcrides.place_zones import timezone_for_place
from vrcrides.timezones import timezone_label

# (country, region, town, lat, lng, zone, label)
PLACES = [
    # One zone per state or province, every zone of both countries.
    ('US', 'NY', 'New York', None, None, 'America/New_York', 'Eastern time'),
    ('US', 'IL', 'Chicago', None, None, 'America/Chicago', 'Central time'),
    ('US', 'CO', 'Denver', None, None, 'America/Denver', 'Mountain time'),
    ('US', 'CA', 'Los Angeles', None, None, 'America/Los_Angeles', 'Pacific time'),
    ('US', 'AK', 'Anchorage', None, None, 'America/Anchorage', 'Alaska time'),
    ('US', 'HI', 'Honolulu', None, None, 'Pacific/Honolulu', 'Hawaii time'),
    ('CA', 'NS', 'Halifax', None, None, 'America/Halifax', 'Atlantic time'),
    ('CA', 'NL', "St. John's", None, None, 'America/St_Johns', 'Newfoundland time'),
    ('CA', 'NL', 'Corner Brook', 48.95, -57.95, 'America/St_Johns', 'Newfoundland time'),
    ('CA', 'SK', 'Regina', None, None, 'America/Regina', 'Central time'),
    ('CA', 'YT', 'Whitehorse', None, None, 'America/Whitehorse', 'Mountain time'),
    ('CA', 'MB', 'Winnipeg', None, None, 'America/Winnipeg', 'Central time'),
    ('CA', 'AB', 'Calgary', None, None, 'America/Edmonton', 'Mountain time'),
    ('CA', 'BC', 'Vancouver', None, None, 'America/Vancouver', 'Pacific time'),
    ('CA', 'NB', 'Moncton', None, None, 'America/Moncton', 'Atlantic time'),
    ('CA', 'PE', 'Charlottetown', None, None, 'America/Halifax', 'Atlantic time'),
    ('CA', 'NT', 'Yellowknife', None, None, 'America/Yellowknife', 'Mountain time'),
    # Arizona: no daylight saving, except the Navajo Nation.
    ('US', 'AZ', 'Phoenix', None, None, 'America/Phoenix', 'Mountain time'),
    ('US', 'AZ', 'Window Rock', None, None, 'America/Denver', 'Mountain time'),
    # Two zones: the main one and the other, by town and by position.
    ('US', 'ID', 'Boise', 43.62, -116.2, 'America/Boise', 'Mountain time'),
    ('US', 'ID', "Coeur d'Alene", None, None, 'America/Los_Angeles', 'Pacific time'),
    ('US', 'ID', 'Somewhere North', 47.0, -116.5, 'America/Los_Angeles', 'Pacific time'),
    ('US', 'OR', 'Portland', None, None, 'America/Los_Angeles', 'Pacific time'),
    ('US', 'OR', 'Ontario', None, None, 'America/Boise', 'Mountain time'),
    ('US', 'FL', 'Miami', None, None, 'America/New_York', 'Eastern time'),
    ('US', 'FL', 'Pensacola', None, None, 'America/Chicago', 'Central time'),
    ('US', 'FL', 'Port St Joe', None, None, 'America/New_York', 'Eastern time'),
    ('US', 'FL', 'Unlisted', 30.4, -86.6, 'America/Chicago', 'Central time'),
    ('US', 'TX', 'Austin', None, None, 'America/Chicago', 'Central time'),
    ('US', 'TX', 'El Paso', None, None, 'America/Denver', 'Mountain time'),
    ('US', 'KS', 'Wichita', None, None, 'America/Chicago', 'Central time'),
    ('US', 'KS', 'Goodland', None, None, 'America/Denver', 'Mountain time'),
    ('US', 'NE', 'Omaha', None, None, 'America/Chicago', 'Central time'),
    ('US', 'NE', 'Scottsbluff', None, None, 'America/Denver', 'Mountain time'),
    ('US', 'SD', 'Sioux Falls', None, None, 'America/Chicago', 'Central time'),
    ('US', 'SD', 'Rapid City', None, None, 'America/Denver', 'Mountain time'),
    ('US', 'SD', 'Pierre', 44.37, -100.35, 'America/Chicago', 'Central time'),
    ('US', 'ND', 'Fargo', None, None, 'America/Chicago', 'Central time'),
    ('US', 'ND', 'Dickinson', None, None, 'America/Denver', 'Mountain time'),
    ('US', 'KY', 'Louisville', 38.25, -85.76, 'America/New_York', 'Eastern time'),
    ('US', 'KY', 'Bowling Green', None, None, 'America/Chicago', 'Central time'),
    ('US', 'KY', 'Unlisted', 37.0, -88.6, 'America/Chicago', 'Central time'),
    ('US', 'TN', 'Nashville', 36.16, -86.78, 'America/Chicago', 'Central time'),
    ('US', 'TN', 'Knoxville', None, None, 'America/New_York', 'Eastern time'),
    ('US', 'TN', 'Unlisted', 35.05, -85.3, 'America/New_York', 'Eastern time'),
    ('US', 'IN', 'Indianapolis', None, None, 'America/Indiana/Indianapolis', 'Eastern time'),
    ('US', 'IN', 'Gary', None, None, 'America/Chicago', 'Central time'),
    ('US', 'IN', 'Evansville', None, None, 'America/Chicago', 'Central time'),
    ('US', 'MI', 'Detroit', None, None, 'America/Detroit', 'Eastern time'),
    ('US', 'MI', 'Iron Mountain', None, None, 'America/Chicago', 'Central time'),
    ('US', 'MI', 'Marquette', 46.54, -87.4, 'America/Detroit', 'Eastern time'),
    ('US', 'AK', 'Adak', None, None, 'America/Adak', 'Hawaii-Aleutian time'),
    ('US', 'NV', 'Las Vegas', None, None, 'America/Los_Angeles', 'Pacific time'),
    ('US', 'NV', 'West Wendover', None, None, 'America/Denver', 'Mountain time'),
    ('CA', 'BC', 'Cranbrook', None, None, 'America/Edmonton', 'Mountain time'),
    ('CA', 'BC', 'Dawson Creek', None, None, 'America/Dawson_Creek', 'Mountain time'),
    ('CA', 'BC', 'Creston', 49.1, -116.51, 'America/Creston', 'Mountain time'),
    ('CA', 'SK', 'Lloydminster', None, None, 'America/Edmonton', 'Mountain time'),
    ('CA', 'ON', 'Toronto', None, None, 'America/Toronto', 'Eastern time'),
    ('CA', 'ON', 'Thunder Bay', 48.38, -89.25, 'America/Toronto', 'Eastern time'),
    ('CA', 'ON', 'Kenora', None, None, 'America/Winnipeg', 'Central time'),
    ('CA', 'ON', 'Atikokan', None, None, 'America/Atikokan', 'Eastern time'),
    ('CA', 'QC', 'Montreal', None, None, 'America/Toronto', 'Eastern time'),
    ('CA', 'QC', 'Cap-aux-Meules', None, None, 'America/Halifax', 'Atlantic time'),
    ('CA', 'QC', 'Blanc-Sablon', None, None, 'America/Blanc-Sablon', 'Atlantic time'),
    ('CA', 'NL', 'Happy Valley-Goose Bay', None, None, 'America/Goose_Bay', 'Atlantic time'),
    ('CA', 'NL', 'Labrador City', 52.95, -66.9, 'America/Goose_Bay', 'Atlantic time'),
    ('CA', 'NU', 'Iqaluit', None, None, 'America/Iqaluit', 'Eastern time'),
    ('CA', 'NU', 'Rankin Inlet', None, None, 'America/Rankin_Inlet', 'Central time'),
    ('CA', 'NU', 'Cambridge Bay', None, None, 'America/Cambridge_Bay', 'Mountain time'),
]


class PlaceZoneTests(SimpleTestCase):
    def test_every_place(self):
        for country, region, town, lat, lng, zone, label in PLACES:
            with self.subTest(town=town, region=region):
                found = timezone_for_place(country, region, town, lat, lng)
                self.assertEqual(found, zone)
                self.assertEqual(timezone_label(found), label)

    def test_full_region_names_and_unknown_regions(self):
        self.assertEqual(timezone_for_place('US', 'Idaho', 'Boise'), 'America/Boise')
        self.assertEqual(timezone_for_place('CA', 'Newfoundland and Labrador', ''), 'America/St_Johns')
        self.assertEqual(timezone_for_place('US', '', ''), 'America/New_York')

    def test_town_words_do_not_collide(self):
        # "west wendover" must not be read as "wes. wendover"; "Saint" and "St" read the same.
        self.assertEqual(timezone_for_place('US', 'NV', 'West  Wendover'), 'America/Denver')
        self.assertEqual(timezone_for_place('US', 'FL', 'Port Saint Joe'), 'America/New_York')

    def test_riley_offer_time_in_boise(self):
        moment = datetime(2027, 1, 1, 13, 31, tzinfo=dt_tz.utc)  # 8:31 AM Eastern
        text = local_time_text(SimpleNamespace(timezone=timezone_for_place('US', 'ID', 'Boise')), moment)
        self.assertEqual(text, 'Jan 1, 2027, 6:31 AM, Mountain time')


class SavedZoneTests(TestCase):
    def test_sale_listing_takes_its_zone_from_its_place(self):
        from accounts.models import User
        from organizations.models import Organization
        from marketplace.models import SaleListing

        owner = User.objects.create_user(email='seller@example.com', password='x' * 12)
        org = Organization.objects.create(name='Seller', owner=owner)
        listing = SaleListing.objects.create(organization=org, year=1966, make='Ford', model='Mustang',
                                             country='US', state='ID', city='Boise', asking_price=10000)
        self.assertEqual(listing.timezone, 'America/Boise')
        listing.city, listing.state = 'Pensacola', 'FL'
        listing.save(update_fields=['city', 'state'])
        listing.refresh_from_db()
        self.assertEqual(listing.timezone, 'America/Chicago')
