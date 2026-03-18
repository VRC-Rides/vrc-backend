from rest_framework import serializers

from .models import Package, Vehicle, VehicleImage


class VehicleImageSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()

    class Meta:
        model = VehicleImage
        fields = ['id', 'url', 'position']
        read_only_fields = fields

    def get_url(self, obj):
        request = self.context.get('request')
        if request and obj.image:
            return request.build_absolute_uri(obj.image.url)
        return obj.image.url if obj.image else None


class VehiclePublicSerializer(serializers.ModelSerializer):
    images = serializers.SerializerMethodField()

    class Meta:
        model = Vehicle
        fields = [
            'id',
            'name',
            'category',
            'capacity',
            'is_active',
            'city',
            'state',
            'created_at',
            'images',
        ]
        read_only_fields = [
            'id', 'name', 'category', 'capacity', 'is_active', 'city', 'state',
            'created_at', 'images',
        ]

    def get_images(self, obj):
        qs = obj.images.all() if hasattr(obj, 'images') else VehicleImage.objects.filter(vehicle=obj).order_by('position', 'id')
        return VehicleImageSerializer(qs, many=True, context=self.context).data


class VehicleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vehicle
        fields = '__all__'
        read_only_fields = ['id', 'created_at']


class PackageSerializer(serializers.ModelSerializer):
    class Meta:
        model = Package
        fields = '__all__'
        read_only_fields = ['id', 'created_at']
