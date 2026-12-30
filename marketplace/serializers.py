from django.utils import timezone
from rest_framework import serializers

from users.serializers import _check_file
from vrcrides.geo import normalize_region
from vrcrides.imaging import image_urls

from .models import Favorite, Offer, SaleDocument, SaleListing, SaleListingImage, SavedSearch
from .services import contacts_for, is_seller, publish_issues

SALE_NOTE = ('VRC Rides connects buyers and sellers only. We do not take payment, hold escrow or transfer title: '
             'the buyer and seller complete the sale themselves.')


class SaleListingImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaleListingImage
        fields = ['id', 'url', 'thumb', 'medium', 'large', 'srcset', 'position']

    def to_representation(self, obj):
        request = self.context.get('request')

        def build(name):
            url = obj.image.storage.url(name)
            return request.build_absolute_uri(url) if request else url

        return {'id': obj.id, 'position': obj.position, **image_urls(obj.image, obj.versions, build)}


PUBLIC_FIELDS = [
    'id', 'title', 'year', 'make', 'model', 'trim', 'era', 'description', 'mileage', 'distance_unit',
    'transmission', 'country', 'state', 'city', 'timezone', 'asking_price', 'currency', 'negotiable', 'vin_masked',
    'title_status', 'condition_report', 'service_history', 'status', 'published_at', 'sold_at', 'images',
    'vehicle', 'seller', 'is_seller', 'sale_note',
]


class SaleListingSerializer(serializers.ModelSerializer):
    """Public view; VIN masked, no seller contact (shared only after an offer is accepted)."""

    vin_masked = serializers.CharField(source='masked_vin', read_only=True)
    images = SaleListingImageSerializer(many=True, read_only=True)
    seller = serializers.SerializerMethodField()
    is_seller = serializers.SerializerMethodField()
    sale_note = serializers.SerializerMethodField()

    class Meta:
        model = SaleListing
        fields = PUBLIC_FIELDS
        read_only_fields = PUBLIC_FIELDS

    def to_representation(self, instance):
        data = super().to_representation(instance)
        distance = getattr(instance, 'distance_km', None)
        if distance is not None:  # only in a distance search
            data['distance_km'] = round(float(distance), 1)
        return data

    def _viewer(self):
        request = self.context.get('request')
        return getattr(request, 'user', None)

    def get_seller(self, obj):
        from trips.services import rating_summary

        owner = obj.organization.owner
        avg, count = rating_summary(owner)
        return {'first_name': owner.first_name, 'verified': obj.organization.is_verified,
                'rating': avg, 'review_count': count, 'member_since': owner.created_at.year}

    def get_is_seller(self, obj):
        return is_seller(self._viewer(), obj)

    def get_sale_note(self, obj):
        return SALE_NOTE


class SaleListingOwnerSerializer(SaleListingSerializer):
    """For the seller: writable, full VIN, publish checklist."""

    publish_issues = serializers.SerializerMethodField()
    state = serializers.CharField(required=False, allow_blank=True, max_length=40)  # name or code; normalized
    open_offer_count = serializers.SerializerMethodField()

    class Meta:
        model = SaleListing
        fields = PUBLIC_FIELDS + ['vin', 'organization', 'publish_issues', 'open_offer_count', 'created_at']
        read_only_fields = [
            'id', 'era', 'currency', 'status', 'published_at', 'sold_at', 'images', 'vin_masked', 'organization',
            'publish_issues', 'open_offer_count', 'created_at', 'seller', 'is_seller', 'sale_note', 'timezone',
        ]

    def get_publish_issues(self, obj):
        return publish_issues(obj) if obj.status in ('draft', 'withdrawn') else []

    def get_open_offer_count(self, obj):
        return obj.offers.filter(status='pending').count()

    def validate(self, attrs):
        country = (attrs.get('country') or getattr(self.instance, 'country', '') or 'US').upper()
        if country not in ('US', 'CA'):
            raise serializers.ValidationError({'country': 'Listings are for the US and Canada only.'})
        attrs['country'] = country
        state = attrs.get('state', getattr(self.instance, 'state', ''))
        if state:
            code = normalize_region(country, state)
            if not code:
                raise serializers.ValidationError({'state': 'Unknown state or province.'})
            attrs['state'] = code
        price = attrs.get('asking_price', getattr(self.instance, 'asking_price', None))
        if price is not None and price < 0:
            raise serializers.ValidationError({'asking_price': 'Price cannot be negative.'})
        year = attrs.get('year', getattr(self.instance, 'year', None))
        if year and (year < 1885 or year > timezone.now().year + 1):
            raise serializers.ValidationError({'year': 'Enter a valid model year.'})
        if 'distance_unit' not in attrs and not self.instance:
            attrs['distance_unit'] = 'km' if country == 'CA' else 'mi'
        if attrs.get('distance_unit', 'mi') not in ('mi', 'km'):
            raise serializers.ValidationError({'distance_unit': 'Use mi or km.'})
        vin = attrs.get('vin')
        if vin is not None:
            attrs['vin'] = vin.strip().upper()
        return attrs


class SaleDocumentSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True)

    class Meta:
        model = SaleDocument
        fields = ['id', 'kind', 'label', 'file', 'created_at']
        read_only_fields = ['id', 'created_at']

    def validate_file(self, value):
        return _check_file(value)


class OfferSerializer(serializers.ModelSerializer):
    listing_title = serializers.SerializerMethodField()
    listing_status = serializers.CharField(source='listing.status', read_only=True)
    viewer_party = serializers.SerializerMethodField()
    can_respond = serializers.SerializerMethodField()
    contacts = serializers.SerializerMethodField()
    buyer_name = serializers.SerializerMethodField()
    asking_price = serializers.DecimalField(source='listing.asking_price', max_digits=12, decimal_places=2,
                                            read_only=True)
    expires_text = serializers.SerializerMethodField()
    timezone = serializers.SerializerMethodField()

    class Meta:
        model = Offer
        fields = [
            'id', 'listing', 'listing_title', 'listing_status', 'made_by', 'parent', 'amount', 'currency', 'message',
            'status', 'expires_at', 'responded_at', 'created_at', 'viewer_party', 'can_respond', 'contacts',
            'buyer_name', 'closed_reason', 'asking_price', 'expires_text', 'timezone',
        ]
        read_only_fields = fields

    def get_expires_text(self, obj):
        """The deadline in the car's own time, with the zone named ("Dec 30, 2026, 9:13 AM, Pacific time"),
        the same rule as every booking deadline and every email."""
        from notifications.facts import _expires_text

        return _expires_text(obj)

    def get_timezone(self, obj):
        from notifications.facts import listing_timezone

        return listing_timezone(obj.listing)

    def _viewer(self):
        request = self.context.get('request')
        return getattr(request, 'user', None)

    def get_listing_title(self, obj):
        return obj.listing.title


    def get_viewer_party(self, obj):
        viewer = self._viewer()
        if obj.buyer_id == getattr(viewer, 'id', None):
            return 'buyer'
        return 'seller' if is_seller(viewer, obj.listing) else None

    def get_can_respond(self, obj):
        party = self.get_viewer_party(obj)
        return bool(party and party != obj.made_by and obj.status == 'pending')

    def get_contacts(self, obj):
        return contacts_for(obj, self._viewer())

    def get_buyer_name(self, obj):
        return obj.buyer.first_name or 'Buyer'


class OfferCreateSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)
    message = serializers.CharField(required=False, allow_blank=True, max_length=2000)


class FavoriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Favorite
        fields = ['id', 'vehicle', 'sale_listing', 'created_at']
        read_only_fields = ['id', 'created_at']

    def validate(self, attrs):
        if bool(attrs.get('vehicle')) == bool(attrs.get('sale_listing')):
            raise serializers.ValidationError('Favorite either a car (vehicle) or a sale listing.')
        return attrs


class SavedSearchSerializer(serializers.ModelSerializer):
    ALLOWED_KEYS = {
        'country', 'state', 'city', 'era', 'make', 'q', 'year_min', 'year_max', 'price_min', 'price_max',
        'transmission', 'drive_mode', 'instant_book', 'title_status', 'sort',
        # Same names the rent search uses, so re-opening a saved search is just these params.
        'near', 'lat', 'lng', 'radius_km', 'start_date', 'end_date',
    }

    class Meta:
        model = SavedSearch
        fields = ['id', 'kind', 'name', 'params', 'alerts_enabled', 'last_alerted_at', 'created_at', 'dates_passed']
        read_only_fields = ['id', 'last_alerted_at', 'created_at', 'dates_passed']

    dates_passed = serializers.SerializerMethodField()

    def get_dates_passed(self, obj):
        return obj.dates_passed()

    def validate_params(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError('params must be an object.')
        unknown = set(value) - self.ALLOWED_KEYS
        if unknown:
            raise serializers.ValidationError(f'Unknown filters: {", ".join(sorted(unknown))}.')
        return {k: str(v)[:100] for k, v in value.items() if v not in (None, '')}
