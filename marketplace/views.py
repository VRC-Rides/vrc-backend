from accounts.verification import require_verified_email
import os

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Max, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.viewsets import GenericViewSet, ModelViewSet

from vrcrides.access import ensure_can_trade, is_admin, org_ids_for, personal_organization_for
from vrcrides.imaging import build_versions, delete_versions
from vrcrides.pagination import ResultsPagination
from vrcrides.storage import private_file_response, validate_image_upload, clean_photo, PUBLIC_PHOTO_MAX_SIDE

from . import services
from .models import Favorite, Offer, SaleDocument, SaleListing, SaleListingImage, SavedSearch
from .search import apply_listing_distance, public_listings, search_listings
from .serializers import (
    FavoriteSerializer,
    OfferCreateSerializer,
    OfferSerializer,
    SaleDocumentSerializer,
    SaleListingImageSerializer,
    SaleListingOwnerSerializer,
    SaleListingSerializer,
    SavedSearchSerializer,
)



def _err(exc):
    return ValidationError(str(exc))


class SaleListingViewSet(ModelViewSet):
    """Buy: public browse of active and under-offer listings. Sellers manage their own."""

    parser_classes = [JSONParser, MultiPartParser, FormParser]
    pagination_class = ResultsPagination

    def get_permissions(self):
        if self.action in ('list', 'retrieve', 'similar'):
            return [AllowAny()]
        return [IsAuthenticated()]

    def _base(self):
        return SaleListing.objects.select_related('organization', 'organization__owner', 'vehicle').prefetch_related(
            'images')

    def get_queryset(self):
        user = self.request.user
        base = self._base()
        if self.action == 'list':
            return apply_listing_distance(
                search_listings(public_listings(base), self.request.query_params), self.request.query_params)
        if self.action == 'retrieve':
            visible = Q(status__in=['active', 'under_offer', 'sold'], hidden_at__isnull=True,
                        organization__owner__suspended_at__isnull=True)
            if user.is_authenticated:
                if is_admin(user):
                    return base
                visible |= Q(organization_id__in=org_ids_for(user))
            return base.filter(visible)
        if is_admin(user):
            return base
        return base.filter(organization_id__in=org_ids_for(user))

    def get_serializer_class(self):
        if self.action in ('create', 'update', 'partial_update', 'mine'):
            return SaleListingOwnerSerializer
        if self.action == 'retrieve' and self.kwargs.get('pk'):
            obj = SaleListing.objects.filter(pk=self.kwargs['pk']).only('organization_id').first()
            if obj and (services.is_seller(self.request.user, obj) or is_admin(self.request.user)):
                return SaleListingOwnerSerializer
        return SaleListingSerializer

    def create(self, request, *args, **kwargs):
        ensure_can_trade(request.user)  # before checking the form, so the answer says why
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        user = self.request.user
        ensure_can_trade(user)
        require_verified_email(user)
        vehicle = serializer.validated_data.get('vehicle')
        if vehicle is not None:
            if vehicle.organization_id not in org_ids_for(user):
                raise ValidationError({'vehicle': 'Choose one of your own cars.'})
            org = vehicle.organization
        else:
            org = personal_organization_for(user)
        serializer.save(organization=org, created_by=user, status=SaleListing.Status.DRAFT)

    def perform_update(self, serializer):
        listing = serializer.instance
        if not is_admin(self.request.user):
            ensure_can_trade(self.request.user)
        if listing.status in (SaleListing.Status.SOLD,):
            raise ValidationError('A sold listing cannot be edited.')
        vehicle = serializer.validated_data.get('vehicle')
        if vehicle is not None and vehicle.organization_id != listing.organization_id:
            raise ValidationError({'vehicle': 'Choose one of your own cars.'})
        serializer.save()

    def destroy(self, request, *args, **kwargs):
        listing = self.get_object()
        if listing.status != SaleListing.Status.DRAFT or listing.offers.exists():
            raise ValidationError('Only a draft with no offers can be deleted; withdraw it instead.')
        listing.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['get'])
    def similar(self, request, pk=None):
        """Public: up to 4 other for-sale cars, nearest first (within 160 km), then the same era, then the rest."""
        from vrcrides.geocoding import order_similar

        from .search import listing_point

        listing = get_object_or_404(self._base().filter(status__in=['active', 'under_offer', 'sold']), pk=pk)
        others = list(public_listings(SaleListing.objects.select_related('vehicle')).exclude(pk=listing.pk))
        picked = order_similar(listing_point(listing), listing.era,
                               [(o.pk, listing_point(o), o.era) for o in others])
        by_id = self._base().in_bulk([pk for pk, _ in picked])
        rows = []
        for pk, km in picked:
            o = by_id[pk]
            o.distance_km = km
            rows.append(o)
        return Response(SaleListingSerializer(rows, many=True, context={'request': request}).data)

    @action(detail=False, methods=['get'])
    def mine(self, request):
        queryset = self._base().filter(organization_id__in=org_ids_for(request.user)).order_by('-id')
        return Response(SaleListingOwnerSerializer(queryset, many=True, context={'request': request}).data)

    def _owned(self, pk) -> SaleListing:
        listing = get_object_or_404(self._base(), pk=pk)
        if not (services.is_seller(self.request.user, listing) or is_admin(self.request.user)):
            raise PermissionDenied('Only the seller can do this.')
        return listing

    def _owner_response(self, listing):
        listing.refresh_from_db()
        return Response(SaleListingOwnerSerializer(listing, context={'request': self.request}).data)

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        ensure_can_trade(request.user)
        require_verified_email(request.user)
        try:
            listing = services.publish(self._owned(pk), request.user)
        except services.MarketplaceError as exc:
            raise _err(exc) from exc
        return self._owner_response(listing)

    @action(detail=True, methods=['post'])
    def withdraw(self, request, pk=None):
        try:
            listing = services.withdraw(self._owned(pk), request.user)
        except services.MarketplaceError as exc:
            raise _err(exc) from exc
        return self._owner_response(listing)

    @action(detail=True, methods=['post'])
    def reopen(self, request, pk=None):
        try:
            listing = services.reopen(self._owned(pk), request.user, request.data.get('reason', ''))
        except services.MarketplaceError as exc:
            raise _err(exc) from exc
        return self._owner_response(listing)

    @action(detail=True, methods=['post'], url_path='mark_sold')
    def mark_sold(self, request, pk=None):
        try:
            listing = services.mark_sold(self._owned(pk), request.user)
        except services.MarketplaceError as exc:
            raise _err(exc) from exc
        return self._owner_response(listing)

    @action(detail=True, methods=['post'], parser_classes=[MultiPartParser, FormParser])
    def add_image(self, request, pk=None):
        listing = self._owned(pk)
        file = request.FILES.get('image')
        if not file:
            raise ValidationError('No image file provided. Use form field "image".')
        try:  # judged by the bytes, not the name or the browser's claim
            validate_image_upload(
                file, max_bytes=int(os.getenv('VEHICLE_IMAGE_MAX_BYTES', str(20 * 1024 * 1024)))
            )
            # Resized and re-encoded: no camera metadata or GPS location is ever stored.
            file = clean_photo(file, max_side=PUBLIC_PHOTO_MAX_SIDE)
        except DjangoValidationError as exc:
            raise ValidationError(exc.messages) from exc
        if listing.images.count() >= 30:
            raise ValidationError('A listing can have at most 30 photos.')
        position = (listing.images.aggregate(m=Max('position'))['m'] or 0) + 1
        image = SaleListingImage.objects.create(listing=listing, image=file, position=position)
        image.versions = build_versions(image.image)
        image.save(update_fields=['versions'])
        return Response(SaleListingImageSerializer(image, context={'request': request}).data,
                        status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='images/(?P<image_id>[0-9]+)/remove')
    def remove_image(self, request, pk=None, image_id=None):
        listing = self._owned(pk)
        image = get_object_or_404(SaleListingImage, listing=listing, pk=image_id)
        delete_versions(image.image)
        image.image.delete(save=False)
        image.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], url_path='images/reorder')
    def reorder_images(self, request, pk=None):
        from assets.views import _clean_order

        listing = self._owned(pk)
        ids = _clean_order(request.data.get('order') if hasattr(request.data, 'get') else None,
                           listing.images.values_list('id', flat=True))
        for position, image_id in enumerate(ids, start=1):
            SaleListingImage.objects.filter(listing=listing, pk=image_id).update(position=position)
        return Response(SaleListingImageSerializer(listing.images.order_by('position', 'id'), many=True,
                                                   context={'request': request}).data)

    @action(detail=True, methods=['get', 'post'], parser_classes=[MultiPartParser, FormParser, JSONParser])
    def documents(self, request, pk=None):
        """Private paperwork: the seller uploads; a buyer sees it only once their offer is accepted."""
        listing = get_object_or_404(self._base(), pk=pk)
        seller = services.is_seller(request.user, listing) or is_admin(request.user)
        if request.method == 'POST':
            if not seller:
                raise PermissionDenied('Only the seller can upload documents.')
            serializer = SaleDocumentSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            doc = serializer.save(listing=listing)
            return Response(SaleDocumentSerializer(doc).data, status=status.HTTP_201_CREATED)
        if not (seller or services.buyer_has_accepted_offer(listing, request.user)):
            raise PermissionDenied('Documents are shared with the buyer after an offer is accepted.')
        return Response(SaleDocumentSerializer(listing.documents.all(), many=True).data)

    @action(detail=True, methods=['get'], url_path='documents/(?P<doc_id>[0-9]+)/file')
    def document_file(self, request, pk=None, doc_id=None):
        listing = get_object_or_404(SaleListing, pk=pk)
        if not (services.is_seller(request.user, listing) or is_admin(request.user)
                or services.buyer_has_accepted_offer(listing, request.user)):
            from django.http import Http404

            raise Http404
        doc = get_object_or_404(SaleDocument, listing=listing, pk=doc_id)
        return private_file_response(doc.file)

    @action(detail=True, methods=['get', 'post'])
    def offers(self, request, pk=None):
        listing = get_object_or_404(self._base(), pk=pk)
        # Drafts and closed listings are not found for others, except buyers who already made an offer.
        if not (services.is_seller(request.user, listing) or is_admin(request.user)
                or public_listings(SaleListing.objects.filter(pk=listing.pk)).exists()
                or listing.offers.filter(buyer=request.user).exists()):
            raise Http404
        if request.method == 'POST':
            ensure_can_trade(request.user)
            require_verified_email(request.user)
            serializer = OfferCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            try:
                offer = services.make_offer(listing, request.user, serializer.validated_data['amount'],
                                            serializer.validated_data.get('message', ''))
            except services.MarketplaceError as exc:
                raise _err(exc) from exc
            return Response(OfferSerializer(offer, context={'request': request}).data, status=status.HTTP_201_CREATED)
        queryset = listing.offers.select_related('buyer', 'listing')
        if not (services.is_seller(request.user, listing) or is_admin(request.user)):
            queryset = queryset.filter(buyer=request.user)
        return Response(OfferSerializer(queryset, many=True, context={'request': request}).data)

    def get_throttles(self):
        if self.action == 'offers' and self.request.method == 'POST':
            self.throttle_scope = 'offers'
            return [*super().get_throttles(), ScopedRateThrottle()]
        return super().get_throttles()


class OfferViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    """My offers: `?as=buyer` (offers I made / received counters on) or `?as=seller`."""

    serializer_class = OfferSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = Offer.objects.select_related('listing', 'listing__organization', 'buyer').order_by('-created_at')
        as_role = self.request.query_params.get('as')
        buyer_q = Q(buyer=user)
        seller_q = Q(listing__organization_id__in=org_ids_for(user))
        if as_role == 'buyer':
            queryset = queryset.filter(buyer_q)
        elif as_role == 'seller':
            queryset = queryset.filter(seller_q)
        elif not is_admin(user):
            queryset = queryset.filter(buyer_q | seller_q)
        status_filter = self.request.query_params.get('status')
        if status_filter:
            queryset = queryset.filter(status__in=status_filter.split(','))
        return queryset

    def _run(self, fn, *args):
        try:
            offer = fn(self.get_object(), self.request.user, *args)
        except services.MarketplaceError as exc:
            raise _err(exc) from exc
        offer.refresh_from_db()
        return Response(OfferSerializer(offer, context={'request': self.request}).data)

    @action(detail=True, methods=['post'])
    def accept(self, request, pk=None):
        ensure_can_trade(request.user)
        return self._run(services.accept_offer)

    @action(detail=True, methods=['post'])
    def decline(self, request, pk=None):
        return self._run(services.decline_offer)

    @action(detail=True, methods=['post'])
    def withdraw(self, request, pk=None):
        return self._run(services.withdraw_offer)

    @action(detail=True, methods=['post'])
    def counter(self, request, pk=None):
        ensure_can_trade(request.user)
        require_verified_email(request.user)
        serializer = OfferCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self._run(services.counter_offer, serializer.validated_data['amount'],
                         serializer.validated_data.get('message', ''))


class FavoriteViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, mixins.DestroyModelMixin, GenericViewSet):
    serializer_class = FavoriteSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Favorite.objects.filter(user=self.request.user)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        target = {'vehicle': data['vehicle']} if data.get('vehicle') else {'sale_listing': data['sale_listing']}
        favorite, created = Favorite.objects.get_or_create(user=request.user, **target)
        return Response(FavoriteSerializer(favorite).data, status=status.HTTP_201_CREATED if created else 200)


class SavedSearchViewSet(ModelViewSet):
    serializer_class = SavedSearchSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return SavedSearch.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        if SavedSearch.objects.filter(user=self.request.user).count() >= 25:
            raise ValidationError('You can save up to 25 searches.')
        serializer.save(user=self.request.user)

