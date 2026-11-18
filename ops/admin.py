from django.contrib import admin

from .models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    AlarmObservation,
    ColdSpot,
    ColdSpotThresholdAudit,
    CorrectiveAction,
    CorrectiveActionEvent,
    HygieneCheck,
    HygieneLine,
    TaskMissedEvent,
    TaskMissedHandling,
    TemperatureReading,
)


class HygieneLineInline(admin.TabularInline):
    model = HygieneLine
    extra = 0


@admin.register(HygieneCheck)
class HygieneCheckAdmin(admin.ModelAdmin):
    list_display = ('work_date', 'organization', 'status', 'created_by', 'completed_at')
    list_filter = ('status', 'work_date')
    inlines = [HygieneLineInline]


@admin.register(ColdSpot)
class ColdSpotAdmin(admin.ModelAdmin):
    list_display = (
        'group_name',
        'label',
        'organization',
        'temp_min_c',
        'temp_max_c',
        'monitoring_enabled',
        'sort_order',
        'is_active',
    )
    list_filter = ('organization', 'is_active', 'monitoring_enabled')


@admin.register(ColdSpotThresholdAudit)
class ColdSpotThresholdAuditAdmin(admin.ModelAdmin):
    list_display = (
        'changed_at',
        'cold_spot',
        'organization',
        'old_min_c',
        'old_max_c',
        'new_min_c',
        'new_max_c',
        'changed_by',
    )
    list_filter = ('organization',)
    readonly_fields = (
        'organization',
        'cold_spot',
        'old_min_c',
        'old_max_c',
        'new_min_c',
        'new_max_c',
        'changed_by',
        'changed_at',
    )


@admin.register(TemperatureReading)
class TemperatureReadingAdmin(admin.ModelAdmin):
    list_display = (
        'recorded_at',
        'cold_spot',
        'value_c',
        'source',
        'manual_context',
        'is_within_limits',
        'organization',
        'recorded_by',
    )
    list_filter = ('organization', 'work_date', 'is_within_limits', 'source', 'manual_context')


class TaskMissedEventInline(admin.TabularInline):
    model = TaskMissedEvent
    extra = 0
    readonly_fields = ('event_type', 'actor', 'at', 'payload')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(TaskMissedHandling)
class TaskMissedHandlingAdmin(admin.ModelAdmin):
    list_display = (
        'occurrence',
        'organization',
        'explained_by',
        'explained_at',
        'reviewed_by',
        'reviewed_at',
    )
    list_filter = ('organization',)
    readonly_fields = (
        'occurrence',
        'organization',
        'reason',
        'follow_up',
        'explained_by',
        'explained_at',
        'reviewed_by',
        'reviewed_at',
        'review_note',
        'created_at',
        'updated_at',
    )
    inlines = [TaskMissedEventInline]


@admin.register(TaskMissedEvent)
class TaskMissedEventAdmin(admin.ModelAdmin):
    list_display = ('at', 'event_type', 'occurrence', 'actor', 'organization')
    list_filter = ('event_type', 'organization')
    readonly_fields = (
        'handling',
        'occurrence',
        'organization',
        'event_type',
        'actor',
        'at',
        'payload',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class AlarmEpisodeReactionInline(admin.TabularInline):
    model = AlarmEpisodeReaction
    extra = 0
    readonly_fields = ('note', 'reacted_by', 'reacted_at')


@admin.register(AlarmEpisode)
class AlarmEpisodeAdmin(admin.ModelAdmin):
    list_display = (
        'started_at',
        'cold_spot',
        'parameter',
        'source',
        'type',
        'triggered_at',
        'recovered_at',
        'violating_reading_count',
        'acknowledged_at',
        'organization',
    )
    list_filter = ('organization', 'parameter', 'source', 'type')
    readonly_fields = ('created_at', 'updated_at')
    inlines = [AlarmEpisodeReactionInline]


@admin.register(AlarmObservation)
class AlarmObservationAdmin(admin.ModelAdmin):
    list_display = (
        'measured_at',
        'cold_spot',
        'parameter',
        'source',
        'value',
        'applied',
        'external_measurement_id',
        'organization',
    )
    list_filter = ('organization', 'parameter', 'source', 'applied')


class CorrectiveActionEventInline(admin.TabularInline):
    model = CorrectiveActionEvent
    extra = 0
    readonly_fields = ('event_type', 'actor', 'at', 'payload')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(CorrectiveAction)
class CorrectiveActionAdmin(admin.ModelAdmin):
    list_display = (
        'number',
        'status',
        'source_type',
        'detected_at',
        'organization',
        'created_by',
        'closed_at',
    )
    list_filter = ('organization', 'status', 'source_type', 'verification_result')
    readonly_fields = ('created_at', 'updated_at')
    inlines = [CorrectiveActionEventInline]


@admin.register(CorrectiveActionEvent)
class CorrectiveActionEventAdmin(admin.ModelAdmin):
    list_display = ('at', 'event_type', 'corrective_action', 'actor')
    list_filter = ('event_type',)
    readonly_fields = ('corrective_action', 'event_type', 'actor', 'at', 'payload')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
