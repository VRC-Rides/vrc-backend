from django.contrib import admin

from .models import Deposit, OrganizationPaymentSettings, Payment, PaymentWebhookEvent

admin.site.register(Payment)
admin.site.register(Deposit)
admin.site.register(OrganizationPaymentSettings)
admin.site.register(PaymentWebhookEvent)
