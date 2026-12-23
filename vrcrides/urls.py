from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .views import health_live, health_ready

from accounts.views import UserViewSet
from users.views import KYCProfileViewSet
from organizations.views import OrganizationViewSet
from assets.views import PackageViewSet, RegionsView, VehicleViewSet
from bookings.views import BookingViewSet
from payments.connect_views import OrganizationPayoutViewSet
from payments.views import DepositViewSet, PaymentViewSet, RazorpayWebhookView, StripeWebhookView
from insurance.views import ClaimViewSet, InsurancePolicyViewSet
from notifications.views import NotificationTaskViewSet
from adminops.views import AnalyticsSnapshotViewSet, AuditLogViewSet

router = DefaultRouter()
router.register('users', UserViewSet)
router.register('kyc', KYCProfileViewSet)
router.register('organizations', OrganizationViewSet, basename='organization')
router.register('vehicles', VehicleViewSet, basename='vehicle')
router.register('packages', PackageViewSet, basename='package')
router.register('bookings', BookingViewSet, basename='booking')
router.register('payments', PaymentViewSet, basename='payment')
router.register('deposits', DepositViewSet, basename='deposit')
router.register('org-payouts', OrganizationPayoutViewSet, basename='org-payouts')
router.register('policies', InsurancePolicyViewSet)
router.register('claims', ClaimViewSet)
router.register('notifications', NotificationTaskViewSet)
router.register('analytics', AnalyticsSnapshotViewSet)
router.register('audit-logs', AuditLogViewSet)

urlpatterns = [
    path('health/live/', health_live, name='health_live'),
    path('health/ready/', health_ready, name='health_ready'),
    path('admin/', admin.site.urls),
    path('api/auth/', include('accounts.auth_urls')),
    path('api/token/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('api/webhooks/stripe/', StripeWebhookView.as_view(), name='stripe_webhook'),
    path('api/meta/regions/', RegionsView.as_view(), name='regions'),
    path('api/', include(router.urls)),
]
if settings.RAZORPAY_ENABLED:  # legacy India gateway; off for the US/Canada launch
    urlpatterns.insert(0, path('api/webhooks/razorpay/', RazorpayWebhookView.as_view(), name='razorpay_webhook'))
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
