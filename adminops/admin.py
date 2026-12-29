from django.contrib import admin

from .models import AnalyticsSnapshot, AuditLog, ContactMessage

admin.site.register(AnalyticsSnapshot)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """History is read-only everywhere on the site."""

    list_display = ('created_at', 'actor', 'action', 'object_type', 'object_id')
    list_filter = ('action',)
    search_fields = ('action', 'object_id', 'reason')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'topic', 'name', 'email', 'handled')
    list_filter = ('topic', 'handled')
    search_fields = ('name', 'email', 'message')
    readonly_fields = ('user', 'name', 'email', 'topic', 'message', 'created_at')

