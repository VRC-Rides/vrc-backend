"""A stranger can't open or change anyone else's things, on any API route.

Builds a small world through the API (an owner with a listed and an unlisted car, a paid and finished
trip with check photos, a damage claim, messages, a published and a draft sale listing with a paperwork
file, an offer, a saved search, a favourite, a report, identity and licence documents), then signs in as a
new member and calls every route that names an object, with every method the route accepts. Each call
must be refused (403/404/405), unless it is on the short list of things any member may do (see PUBLIC).
A new route is checked automatically; a route whose objects this world doesn't create fails the test, so
the world has to grow with the API.
"""
import re
from django.urls import get_resolver
from django.urls.resolvers import URLResolver

from assets.models import Vehicle
from marketplace.models import SaleListing
from messaging.models import Report
from adminops.models import AnalyticsSnapshot
from bookings.models import Booking
from bookings.tests_e2e import E2EBase, pdf, png
from insurance.models import Claim, InsurancePolicy
from payments.models import Deposit, Dispute, Payment, Refund

REFUSED = {403, 404, 405}

# (method, path pattern, allowed statuses): things any signed-in member may do with someone else's
# public listing. Everything else must be refused.
PUBLIC = [
    ('get', r'/api/vehicles/{listed}/', {200}),
    ('head', r'/api/vehicles/{listed}/', {200}),
    ('get', r'/api/vehicles/{listed}/(available_slots|availability|calendar|similar|addons)/', {200}),
    ('head', r'/api/vehicles/{listed}/(available_slots|availability|calendar|similar|addons)/', {200}),
    ('get', r'/api/sale-listings/{published}/', {200}),
    ('head', r'/api/sale-listings/{published}/', {200}),
    ('get', r'/api/sale-listings/{published}/(similar|offers)/', {200}),   # offers: only the caller's own
    ('head', r'/api/sale-listings/{published}/(similar|offers)/', {200}),
    ('post', r'/api/sale-listings/{published}/offers/', {201, 400}),        # making an offer
    ('get', r'/api/packages/\d+/', {200}),                                 # add-ons shown on car pages
    ('head', r'/api/packages/\d+/', {200}),
    ('post', r'/api/bookings/\d+/confirm/', {400}),                          # removed: always "no"
]

BODY = {
    'amount': '1000.00', 'message': 'x', 'body': 'x', 'comment': 'x', 'rating': 5, 'reason': 'x',
    'description': 'x', 'decision': 'approve', 'approved_amount': '1.00', 'daily_rate': '1.00', 'name': 'x',
    'title': 'x', 'start_date': '2030-03-01', 'end_date': '2030-03-02', 'order': [], 'kind': 'check_in',
    'odometer': 1, 'fuel_level': 50, 'return_url': 'https://x.test/', 'refresh_url': 'https://x.test/',
}


def object_routes():
    def walk(patterns, prefix=''):
        for p in patterns:
            if isinstance(p, URLResolver):
                yield from walk(p.url_patterns, prefix + str(p.pattern))
            else:
                yield prefix + str(p.pattern), p.callback
    for raw, callback in walk(get_resolver().url_patterns):
        actions = getattr(callback, 'actions', None)
        if raw.startswith('api') and 'format' not in raw and actions and re.search(r'\(\?P<(pk|organization_id)>', raw):
            yield raw, getattr(callback, 'cls'), dict(actions)


def model_of(viewset):
    if viewset.__name__ == 'VehicleViewSet':
        return Vehicle
    if viewset.__name__ == 'SaleListingViewSet':
        return SaleListing
    queryset = getattr(viewset, 'queryset', None)
    if queryset is not None:
        return queryset.model
    meta = getattr(getattr(viewset, 'serializer_class', None), 'Meta', None)
    return getattr(meta, 'model', None)


class StrangerCannotTouchOthersThingsTests(E2EBase):
    def build_world(self):
        owner = self.signup('owner.world@test.com')
        car = self.list_car(owner, make='Chevrolet', model='Corvette', rate='250.00')
        hidden = self.list_car(owner, make='Ford', model='Falcon', rate='150.00')
        org = self.verify_owner(owner)
        Vehicle.objects.filter(pk=hidden['id']).update(is_active=False)
        self.as_user(owner)
        self.ok(self.client.post(f"/api/vehicles/{car['id']}/blocked_dates/",
                                 {'start_date': '2030-01-01', 'end_date': '2030-01-02'}, format='json'), 201)

        renter = self.signup('renter.world@test.com')
        self.add_licence(renter)
        booking = self.book(renter, car['id'], start_days=10, nights=2)
        self.pay(renter, booking['id'])
        self.move_start(booking['id'], hours_from_now=1)
        url = f"/api/bookings/{booking['id']}/checks/"
        def three():
            return {'photos': [png('front.png'), png('back.png'), png('odometer.png')],
                    'photo_kinds': ['car', 'car', 'odometer'], 'early_return_ok': 'true'}
        self.as_user(renter)
        self.ok(self.client.post(url, {'kind': 'check_in', 'odometer': 100, 'fuel_level': 100, **three()},
                                 format='multipart'), 201)
        self.as_user(owner)
        self.ok(self.client.post(url, {'kind': 'check_in', 'confirm': 'true'}, format='multipart'), 201)
        self.ok(self.client.post(url, {'kind': 'check_out', 'odometer': 180, 'fuel_level': 75, **three()},
                                 format='multipart'), 201)
        self.as_user(renter)
        self.ok(self.client.post(url, {'kind': 'check_out', 'confirm': 'true', 'early_return_ok': 'true'},
                                 format='multipart'), 201)
        self.as_user(owner)
        self.ok(self.client.post(f"/api/bookings/{booking['id']}/damage_claim/", {
            'description': 'Scratch on the door.', 'amount_requested': '120.00', 'photos': [png('door.png')]},
            format='multipart'), 201)
        self.as_user(renter)
        self.ok(self.client.post('/api/conversations/', {'booking': booking['id'], 'body': 'Thanks!'}, format='json'), 201)
        self.ok(self.client.post('/api/saved-searches/', {'kind': 'rent', 'name': 'Corvettes', 'params': {'make': 'Chevrolet'}},
                                 format='json'), 201)
        self.ok(self.client.post('/api/favorites/', {'vehicle': car['id']}, format='json'), 201)
        Report.objects.create(reporter=renter, kind=Report.Kind.VEHICLE, object_id=car['id'], reason=Report.Reason.OTHER)

        self.as_user(owner)
        listing = self.ok(self.client.post('/api/sale-listings/', {
            'vehicle': car['id'], 'title': '1977 Chevrolet Corvette', 'year': 1977, 'make': 'Chevrolet',
            'model': 'Corvette', 'state': 'ID', 'city': 'Boise', 'asking_price': '32000.00', 'vin': '1Z37L7S400001',
            'title_status': 'clean', 'description': 'Two owners.'}, format='json'), 201)
        self.ok(self.client.post(f"/api/sale-listings/{listing['id']}/add_image/", {'image': png()}, format='multipart'), 201)
        self.ok(self.client.post(f"/api/sale-listings/{listing['id']}/documents/", {'file': pdf(), 'kind': 'title'},
                                 format='multipart'), 201)
        self.ok(self.client.post(f"/api/sale-listings/{listing['id']}/publish/"))
        draft = self.ok(self.client.post('/api/sale-listings/', {
            'title': '1964 Ford Falcon', 'year': 1964, 'make': 'Ford', 'model': 'Falcon', 'state': 'ID', 'city': 'Boise',
            'asking_price': '12000.00', 'title_status': 'clean', 'description': 'Draft.'}, format='json'), 201)
        self.as_user(owner)
        self.ok(self.client.post(f"/api/vehicles/{car['id']}/addons/", {'name': 'Picnic basket', 'base_price': '20.00'},
                                 format='json'), 201)
        self.as_user(renter)
        self.ok(self.client.post(f"/api/bookings/{booking['id']}/reviews/", {'rating': 5, 'comment': 'Lovely.'},
                                 format='json'), 201)
        # Money and staff records the API only creates from Stripe events or jobs.
        trip = Booking.objects.get(pk=booking['id'])
        payment = Payment.objects.get(booking=trip)
        Deposit.objects.create(user=renter, booking=trip, amount='500.00')
        Refund.objects.create(payment=payment, amount='10.00', currency='USD', reason=Refund.Reason.choices[0][0],
                              idempotency_key='world-refund')
        Dispute.objects.create(payment=payment, stripe_dispute_id='dp_world')
        Claim.objects.create(booking=trip, policy=InsurancePolicy.objects.filter(vehicle_id=car['id']).first(),
                             claim_amount='100.00')
        AnalyticsSnapshot.objects.create(key='world')
        buyer = self.signup('buyer.world@test.com')
        self.as_user(buyer)
        self.ok(self.client.post(f"/api/sale-listings/{listing['id']}/offers/", {'amount': '28000.00'}, format='json'), 201)
        return {'listed': car['id'], 'published': listing['id'], 'draft': draft['id'], 'org': org.id}

    def test_every_object_route_refuses_a_stranger(self):
        world = self.build_world()
        # Everything that exists now belongs to someone else; what the stranger makes later is theirs.
        routes = [(raw, actions, list(model.objects.values_list('pk', flat=True)) if model else [])
                  for raw, viewset, actions in object_routes() for model in [model_of(viewset)]]
        stranger = self.signup('stranger@test.com')
        self.add_licence(stranger)
        self.as_user(stranger)
        allowed = [(m, re.compile('^' + p.format(**world) + '$'), codes) for m, p, codes in PUBLIC]
        leaks, uncovered, checked = [], [], 0
        for raw, actions, ids in routes:
            if not ids:
                uncovered.append(raw)
                continue
            for pk in ids:
                path = '/' + re.sub(r'\(\?P<(pk|organization_id)>[^)]*\)', str(pk), raw)
                path = re.sub(r'\(\?P<(image_id|doc_id|block_id)>[^)]*\)', '1', path)
                path = re.sub(r'\(\?P<field>[^)]*\)', 'id_document', path)
                path = path.replace('^', '').replace('$', '')
                for method in actions:
                    data = BODY if method not in ('get', 'head', 'options', 'delete') else None
                    response = getattr(self.client, method)(path, data, format='json') if data else getattr(self.client, method)(path)
                    checked += 1
                    code = response.status_code
                    ok = next((codes for m, rx, codes in allowed if m == method and rx.match(path)), None)
                    if code in REFUSED or (ok and code in ok):
                        continue
                    leaks.append(f'{method.upper()} {path} -> {code}')
        self.assertEqual(uncovered, [], 'routes whose objects this test does not create yet')
        self.assertEqual(leaks, [], f'a stranger got through ({checked} calls checked)')
        self.assertGreater(checked, 200)

    def test_offers_list_on_someone_elses_listing_shows_only_the_callers_own(self):
        world = self.build_world()
        stranger = self.signup('stranger2@test.com')
        self.as_user(stranger)
        self.assertEqual(self.client.get(f"/api/sale-listings/{world['published']}/offers/").data, [])

    def test_draft_sale_listing_is_not_found_for_strangers(self):
        world = self.build_world()
        self.as_user(self.signup('stranger4@test.com'))
        self.assertEqual(self.client.get(f"/api/sale-listings/{world['draft']}/offers/").status_code, 404)
        self.assertEqual(self.client.post(f"/api/sale-listings/{world['draft']}/offers/", {'amount': '9000.00'},
                                          format='json').status_code, 404)

    def test_unlisted_car_calendar_is_hidden_from_strangers(self):
        self.build_world()
        hidden = Vehicle.objects.get(model='Falcon')
        self.as_user(self.signup('stranger3@test.com'))
        self.assertEqual(self.client.get(f'/api/vehicles/{hidden.pk}/calendar/').status_code, 404)
        self.assertEqual(self.client.get(f'/api/vehicles/{hidden.pk}/available_slots/').status_code, 404)
        self.assertEqual(self.client.get(f'/api/vehicles/{hidden.pk}/availability/').status_code, 404)


del E2EBase  # imported for its helpers; its own tests run in bookings.tests_e2e
