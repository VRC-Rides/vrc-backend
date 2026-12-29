from django.conf import settings
from accounts.photo_credits import PhotoCreditsView
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from accounts.auth_views import ThrottledTokenObtainPairView
from notifications.push_views import NotificationSettingsView, PushDeviceRemoveView, PushDeviceView

from .todo import TodoView
from .views import health_jobs, health_live, health_ready, robots_txt

from accounts.views import UserViewSet
from users.views import DriverLicenseViewSet, KYCProfileViewSet
from trips.views import DamageClaimViewSet, ReviewViewSet, TripPhotoView
from organizations.views import OrganizationViewSet
from assets.views import MapMetaView, PackageViewSet, RegionsView, VehicleViewSet
from assets.search_views import PlaceSuggestionsView, SearchSummaryView
from bookings.guest_views import (
    CheckoutView,
    GuestBookingView,
    GuestClaimView,
    GuestKeepView,
    GuestTripLostView,
    GuestTripReplaceView,
    GuestTripView,
)
from bookings.views import BookingViewSet
from payments.connect_views import OrganizationPayoutViewSet
from payments.views import AdminDisputeViewSet, AdminRefundViewSet, DepositViewSet, PaymentViewSet, RazorpayWebhookView, StripeAccountEventsWebhookView, StripeWebhookView
from insurance.views import BookingInsuranceViewSet, ClaimViewSet, InsurancePolicyViewSet
from notifications.ses_events import SesEventsView
from notifications.views import NotificationTaskViewSet
from notifications.unsubscribe import stop_saved_search
from marketplace.views import FavoriteViewSet, OfferViewSet, SaleListingViewSet, SavedSearchViewSet
from messaging.views import ConversationViewSet, ReportViewSet
from adminops.views import AnalyticsSnapshotViewSet, AuditLogViewSet, ContactView

# No API root listing outside development (it is a developer page).
router = DefaultRouter()
router.include_root_view = settings.DEBUG
router.register('users', UserViewSet)
router.register('kyc', KYCProfileViewSet, basename='kycprofile')
router.register('licenses', DriverLicenseViewSet, basename='license')
router.register('organizations', OrganizationViewSet, basename='organization')
router.register('vehicles', VehicleViewSet, basename='vehicle')
router.register('packages', PackageViewSet, basename='package')
router.register('bookings', BookingViewSet, basename='booking')
router.register('payments', PaymentViewSet, basename='payment')
router.register('deposits', DepositViewSet, basename='deposit')
router.register('refunds', AdminRefundViewSet, basename='refund')
router.register('disputes', AdminDisputeViewSet, basename='dispute')
router.register('org-payouts', OrganizationPayoutViewSet, basename='org-payouts')
router.register('policies', InsurancePolicyViewSet, basename='policy')
router.register('booking-insurance', BookingInsuranceViewSet, basename='booking-insurance')
router.register('damage-claims', DamageClaimViewSet, basename='damage-claim')
router.register('reviews', ReviewViewSet, basename='review')
router.register('claims', ClaimViewSet)
router.register('sale-listings', SaleListingViewSet, basename='sale-listing')
router.register('offers', OfferViewSet, basename='offer')
router.register('favorites', FavoriteViewSet, basename='favorite')
router.register('saved-searches', SavedSearchViewSet, basename='saved-search')
router.register('conversations', ConversationViewSet, basename='conversation')
router.register('reports', ReportViewSet, basename='report')
router.register('notifications', NotificationTaskViewSet)
router.register('analytics', AnalyticsSnapshotViewSet)
router.register('audit-logs', AuditLogViewSet)

urlpatterns = [
    path('robots.txt', robots_txt, name='robots_txt'),
    path('health/live/', health_live, name='health_live'),
    path('health/ready/', health_ready, name='health_ready'),
    path('health/jobs/', health_jobs, name='health_jobs'),
    path('admin/', admin.site.urls),
    path('api/auth/', include('accounts.auth_urls')),
    path('api/account/', include('accounts.account_urls')),
    path('api/account/notification-settings/', NotificationSettingsView.as_view(), name='notification_settings'),
    path('api/push/devices/', PushDeviceView.as_view(), name='push_devices'),
    path('api/push/devices/remove/', PushDeviceRemoveView.as_view(), name='push_devices_remove'),
    path('api/notifications/ses-events/', SesEventsView.as_view(), name='ses_events'),
    path('api/saved-searches/stop/', stop_saved_search, name='saved_search_stop'),
    path('api/token/', ThrottledTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('api/webhooks/stripe/', StripeWebhookView.as_view(), name='stripe_webhook'),
    path('api/webhooks/stripe/accounts/', StripeAccountEventsWebhookView.as_view(), name='stripe_accounts_webhook'),
    path('api/contact/', ContactView.as_view(), name='contact'),
    path('api/photo-credits/', PhotoCreditsView.as_view(), name='photo_credits'),
    path('api/meta/regions/', RegionsView.as_view(), name='regions'),
    path('api/meta/map/', MapMetaView.as_view(), name='map_meta'),
    path('api/me/todo/', TodoView.as_view(), name='me_todo'),
    path('api/search/', SearchSummaryView.as_view(), name='search_summary'),
    path('api/places/', PlaceSuggestionsView.as_view(), name='place_suggestions'),
    path('api/trip-photos/<str:kind>/<int:pk>/', TripPhotoView.as_view(), name='trip_photo'),
    path('api/checkout/', CheckoutView.as_view(), name='checkout'),
    path('api/guest/bookings/', GuestBookingView.as_view(), name='guest_bookings'),
    path('api/guest/trip/', GuestTripView.as_view(), name='guest_trip'),
    path('api/guest/trip/replace/', GuestTripReplaceView.as_view(), name='guest_trip_replace'),
    path('api/guest/trip/lost/', GuestTripLostView.as_view(), name='guest_trip_lost'),
    path('api/guest/trip/keep/', GuestKeepView.as_view(), name='guest_trip_keep'),
    path('api/guest/trip/claim/', GuestClaimView.as_view(), name='guest_trip_claim'),
    path('api/admin/', include('adminops.console_urls')),
    path('api/', include(router.urls)),
]
if settings.RAZORPAY_ENABLED:  # legacy India gateway; off for the US/Canada launch
    urlpatterns.insert(0, path('api/webhooks/razorpay/', RazorpayWebhookView.as_view(), name='razorpay_webhook'))
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

if settings.ENVIRONMENT != 'production':
    admin.site.site_header = f'VRC Rides admin ({settings.ENVIRONMENT.upper()}: test data only)'
