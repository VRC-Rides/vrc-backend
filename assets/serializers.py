from decimal import Decimal

from rest_framework import serializers

from organizations.models import OrganizationMember
from vrcrides.geo import SUPPORTED_COUNTRIES, normalize_region, valid_postal_code
from vrcrides.imaging import image_urls

from .listing import can_publish, is_draft, listing_checklist, owner_checklist
from .models import Package, Vehicle, VehicleImage

PUBLIC_FIELDS = [
    'id', 'name', 'year', 'make', 'model', 'trim', 'era', 'category', 'description', 'mileage', 'distance_unit',
    'transmission', 'fuel', 'condition', 'capacity', 'seats', 'country', 'state', 'city', 'timezone', 'timezone_label',
    'min_renter_age', 'daily_distance_limit', 'drive_mode', 'currency', 'daily_rate', 'weekend_rate', 'min_days',
    'security_deposit', 'cancellation_policy', 'instant_book', 'is_active', 'created_at', 'images', 'owner',
    'addons', 'for_sale_listing_id', 'approx_latitude', 'approx_longitude', 'neighborhood', 'area', 'public_address',
    'pickup_hours', 'turnaround_hours',
]

# Never public: registration_number, address_line, postal_code, pickup_instructions.
OWNER_EXTRA_FIELDS = [
    'organization', 'registration_number', 'address_line', 'postal_code', 'pickup_instructions', 'checklist',
    'is_listed', 'is_draft', 'can_publish', 'published_at', 'updated_at', 'pickup_hours_start', 'pickup_hours_end',
    'show_exact_address',
]

# Area circle radius by where the approximate position came from.
AREA_RADIUS_M = {('US', 'postal'): 2500, ('CA', 'postal'): 3500, 'town': 6000}


def area_for(vehicle) -> dict | None:
    """The map area: an exact point only when the owner chose to show a business address, else a circle around
    the ZIP / postal area or town centre. Never the private street address."""
    if vehicle.show_exact_address and vehicle.exact_latitude is not None:
        return {'lat': float(vehicle.exact_latitude), 'lng': float(vehicle.exact_longitude), 'radius_m': 0,
                'exact': True}
    if vehicle.approx_latitude is None:
        return None
    precision = vehicle.location_precision or 'town'
    radius = AREA_RADIUS_M.get((vehicle.country, precision)) or AREA_RADIUS_M['town']
    return {'lat': float(vehicle.approx_latitude), 'lng': float(vehicle.approx_longitude), 'radius_m': radius,
            'exact': False}


def distance_text(km, country: str, *, suffix: str = 'from you') -> str:
    """"12 miles from you" (a person in the US) or "19 km from you" (in Canada). `country` is where the person
    is, or the car's country when that is not known."""
    if country == 'CA':
        value, unit = km, 'km'
    else:
        value, unit = km * 0.621371, 'miles'
    if value < 1:
        return f'Under 1 {"mile" if unit == "miles" else "km"} {suffix}'
    n = round(value)
    if unit == 'miles' and n == 1:
        unit = 'mile'
    return f'{n} {unit} {suffix}'


class VehicleImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = VehicleImage
        fields = ['id', 'url', 'thumb', 'medium', 'large', 'srcset', 'position']
        read_only_fields = fields

    def to_representation(self, obj):
        data = {'id': obj.id, 'position': obj.position}
        if not obj.image:
            return {**data, 'url': None, 'thumb': None, 'medium': None, 'large': None, 'srcset': ''}
        request = self.context.get('request')

        def build(name):
            url = obj.image.storage.url(name)
            return request.build_absolute_uri(url) if request else url

        return {**data, **image_urls(obj.image, obj.versions, build)}


class PackageSerializer(serializers.ModelSerializer):
    currency = serializers.CharField(source='vehicle.currency', read_only=True, default=None)

    class Meta:
        model = Package
        fields = ['id', 'name', 'description', 'vehicle', 'base_price', 'currency', 'is_active', 'created_at']
        read_only_fields = ['id', 'vehicle', 'currency', 'created_at']

    def validate_base_price(self, value):
        if value is None or value < 0:
            raise serializers.ValidationError('Price must be zero or more.')
        return value


def owner_summary(org) -> dict | None:
    if org is None:
        return None
    owner = org.owner
    from trips.services import rating_summary

    rating, count = rating_summary(owner)
    return {
        'name': owner.display_name if owner else org.name,
        'organization_name': org.name,
        'member_since': owner.created_at.date().isoformat() if owner else None,
        'approved': org.is_verified,
        'rating': rating,
        'review_count': count,
    }


class VehiclePublicSerializer(serializers.ModelSerializer):
    images = serializers.SerializerMethodField()
    seats = serializers.IntegerField(source='capacity', read_only=True)
    owner = serializers.SerializerMethodField()
    addons = serializers.SerializerMethodField()
    for_sale_listing_id = serializers.SerializerMethodField()
    timezone_label = serializers.SerializerMethodField()
    area = serializers.SerializerMethodField()
    public_address = serializers.SerializerMethodField()
    pickup_hours = serializers.SerializerMethodField()

    class Meta:
        model = Vehicle
        fields = PUBLIC_FIELDS
        read_only_fields = PUBLIC_FIELDS

    def get_area(self, obj):
        return area_for(obj)

    def get_public_address(self, obj):
        if not obj.show_exact_address or not obj.address_line:
            return None
        return ', '.join(p for p in (obj.address_line, obj.city, obj.state) if p)

    def get_pickup_hours(self, obj):
        return {'start': obj.pickup_hours_start.strftime('%H:%M'), 'end': obj.pickup_hours_end.strftime('%H:%M')}

    def get_timezone_label(self, obj):
        from vrcrides.timezones import timezone_label

        return timezone_label(obj.timezone)

    def get_images(self, obj):
        return VehicleImageSerializer(obj.images.all(), many=True, context=self.context).data

    def to_representation(self, instance):
        data = super().to_representation(instance)
        distance = getattr(instance, 'distance_km', None)
        if distance is not None:  # only when the request gave a place or position
            data['distance_km'] = round(float(distance), 1)
            data['distance_text'] = distance_text(float(distance),
                                                  self.context.get('distance_country') or instance.country,
                                                  suffix=self.context.get('distance_suffix', 'from you'))
        return data

    def get_owner(self, obj):
        return owner_summary(obj.organization)

    def get_addons(self, obj):
        return PackageSerializer(obj.addons.filter(is_active=True), many=True).data

    def get_for_sale_listing_id(self, obj):
        from marketplace.models import SaleListing

        listing = SaleListing.objects.filter(vehicle=obj, status=SaleListing.Status.ACTIVE).only('id').first()
        return listing.id if listing else None


class VehicleOwnerSerializer(VehiclePublicSerializer):
    """For the car's owner (and admins): all fields, writable, plus the listing checklist."""

    seats = serializers.IntegerField(source='capacity', required=False, min_value=1, max_value=60)
    checklist = serializers.SerializerMethodField()
    is_listed = serializers.SerializerMethodField()
    is_draft = serializers.SerializerMethodField()
    can_publish = serializers.SerializerMethodField()
    registration_number = serializers.CharField(max_length=40)
    organization = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = Vehicle
        fields = PUBLIC_FIELDS + OWNER_EXTRA_FIELDS
        read_only_fields = [
            'id', 'era', 'category', 'currency', 'created_at', 'updated_at', 'images', 'owner', 'addons',
            'checklist', 'is_listed', 'is_draft', 'can_publish', 'published_at', 'organization', 'for_sale_listing_id',
        ]
        extra_kwargs = {
            'name': {'required': False, 'allow_blank': True},
            'capacity': {'required': False},
            'pickup_hours_start': {'required': False},
            'pickup_hours_end': {'required': False},
            'turnaround_hours': {'required': False, 'min_value': 0, 'max_value': 24},
            'neighborhood': {'required': False},
        }

    def get_checklist(self, obj):
        return owner_checklist(obj)

    def get_is_draft(self, obj):
        return is_draft(obj)

    def get_can_publish(self, obj):
        return can_publish(obj)

    def get_is_listed(self, obj):
        return all(item['done'] for item in listing_checklist(obj))

    def validate_registration_number(self, value):
        value = value.strip().upper()
        qs = Vehicle.objects.filter(registration_number__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError('A car with this registration number is already listed.')
        return value

    def validate(self, attrs):
        if not self.instance and 'country' not in attrs:
            user = getattr(self.context.get('request'), 'user', None)
            if getattr(user, 'country', '') in SUPPORTED_COUNTRIES:
                attrs['country'] = user.country  # a Canadian owner's new car defaults to Canada
        country = attrs.get('country', getattr(self.instance, 'country', 'US'))
        if country not in SUPPORTED_COUNTRIES:
            raise serializers.ValidationError({'country': 'Cars must be in the United States or Canada.'})
        state = attrs.get('state', getattr(self.instance, 'state', ''))
        if state:
            code = normalize_region(country, state)
            if not code:
                label = 'province' if country == 'CA' else 'state'
                raise serializers.ValidationError({'state': f'Unknown {label} for {country}.'})
            attrs['state'] = code
        postal = attrs.get('postal_code', getattr(self.instance, 'postal_code', ''))
        if postal and not valid_postal_code(country, postal):
            label = 'postal code' if country == 'CA' else 'ZIP code'
            raise serializers.ValidationError({'postal_code': f'Enter a valid {label}.'})
        if postal:
            attrs['postal_code'] = postal.strip().upper()
        if 'country' in attrs and self.instance and attrs['country'] != self.instance.country:
            if self.instance.bookings.exists():
                raise serializers.ValidationError({'country': "Country can't change once a car has bookings."})
        if 'country' in attrs and 'distance_unit' not in attrs and not self.instance:
            attrs['distance_unit'] = 'km' if country == 'CA' else 'mi'
        if 'timezone' in attrs and attrs['timezone']:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

            try:
                ZoneInfo(attrs['timezone'])
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise serializers.ValidationError({'timezone': 'Unknown time zone.'}) from exc
        elif 'state' in attrs or 'country' in attrs:
            # Recompute the default time zone from the new location.
            attrs['timezone'] = ''
        start = attrs.get('pickup_hours_start', getattr(self.instance, 'pickup_hours_start', None))
        end = attrs.get('pickup_hours_end', getattr(self.instance, 'pickup_hours_end', None))
        if start and end and end <= start:
            raise serializers.ValidationError({'pickup_hours_end': 'Pickup hours must end after they start.'})
        for key in ('pickup_hours_start', 'pickup_hours_end'):
            value = attrs.get(key)
            if value is not None and (value.minute % 15 or value.second):
                raise serializers.ValidationError({key: 'Use 15-minute steps.'})
        for key in ('daily_rate', 'weekend_rate', 'security_deposit'):
            value = attrs.get(key)
            if value is not None and Decimal(value) < 0:
                raise serializers.ValidationError({key: 'Must be zero or more.'})
        if attrs.get('daily_rate') is not None and Decimal(attrs['daily_rate']) == 0:
            raise serializers.ValidationError({'daily_rate': 'Daily rate must be more than zero.'})
        year = attrs.get('year')
        if year is not None:
            from django.utils import timezone

            if year > timezone.now().year + 1:
                raise serializers.ValidationError({'year': 'Year is in the future.'})
        return attrs


def user_can_list_for(user, organization) -> bool:
    return OrganizationMember.objects.filter(user=user, organization=organization).exists()
