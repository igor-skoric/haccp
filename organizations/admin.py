from django.contrib import admin

from .models import (
    Company,
    Industry,
    Membership,
    Organization,
    OrganizationLifecycleEvent,
    OrganizationSettings,
    PlatformSupportEvent,
)


@admin.register(Industry)
class IndustryAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'sort_order')
    prepopulated_fields = {'code': ('name',)}
    search_fields = ('name', 'code')


class OrganizationSettingsInline(admin.StackedInline):
    model = OrganizationSettings
    can_delete = False
    extra = 0


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'archived_at', 'created_at')
    search_fields = ('name', 'slug')
    readonly_fields = ('created_at', 'archived_at', 'archived_by', 'archive_reason')
    actions = None

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    list_display = ('name', 'company', 'industry', 'slug', 'archived_at', 'created_at')
    list_filter = ('industry', 'company')
    search_fields = ('name', 'slug', 'company__name')
    readonly_fields = ('created_at', 'archived_at', 'archived_by', 'archive_reason')
    inlines = (OrganizationSettingsInline,)
    actions = None

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(OrganizationLifecycleEvent)
class OrganizationLifecycleEventAdmin(admin.ModelAdmin):
    list_display = ('at', 'event_type', 'organization', 'company', 'actor')
    list_filter = ('event_type',)
    readonly_fields = (
        'organization', 'company', 'event_type', 'at', 'actor', 'reason', 'payload',
    )
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ('user', 'company', 'location', 'role')
    list_filter = ('role', 'company')
    search_fields = ('user__username', 'company__name', 'location__name')
    autocomplete_fields = ('user', 'company', 'location')


@admin.register(PlatformSupportEvent)
class PlatformSupportEventAdmin(admin.ModelAdmin):
    list_display = ('at', 'event_type', 'organization', 'company', 'actor')
    list_filter = ('event_type',)
    readonly_fields = ('actor', 'organization', 'company', 'event_type', 'at')
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
