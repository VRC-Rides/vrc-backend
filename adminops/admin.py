from django.contrib import admin

from .models import AnalyticsSnapshot, AuditLog, ContactMessage

admin.site.register(AnalyticsSnapshot)
admin.site.register(AuditLog)


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'topic', 'name', 'email', 'handled')
    list_filter = ('topic', 'handled')
    search_fields = ('name', 'email', 'message')
    readonly_fields = ('user', 'name', 'email', 'topic', 'message', 'created_at')

