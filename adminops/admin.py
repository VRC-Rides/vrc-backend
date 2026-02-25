from django.contrib import admin

from .models import AnalyticsSnapshot, AuditLog

admin.site.register(AnalyticsSnapshot)
admin.site.register(AuditLog)
