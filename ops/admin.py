from django.contrib import admin

from .models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    AlarmObservation,
    ColdSpot,
    ColdSpotConfigurationEvent,
    ColdSpotThresholdAudit,
    CorrectiveAction,
    CorrectiveActionEvent,
    HygieneCheck,
    HygieneLine,
    OrganizationTaskSyncState,
    TaskMissedEvent,
    TaskMissedHandling,
    TaskSchedulerLock,
    TaskSchedulerRun,
    TemperatureDutyObligation,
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
        'room',
        'group_name',
        'label',
        'organization',
        'temp_min_c',
        'temp_max_c',
        'device_id',
        'monitoring_enabled',
        'sort_order',
        'is_active',
    )
    list_filter = ('organization', 'is_active', 'monitoring_enabled')

    def save_model(self, request, obj, form, change):
        if not change:
            super().save_model(request, obj, form, change)
            return
        from ops.temperatures import set_cold_spot_active, update_cold_spot_config

        allowed = {
            'room',
            'label',
            'description',
            'device_id',
            'temp_min_c',
            'temp_max_c',
            'monitoring_enabled',
            'expected_interval_minutes',
            'alarm_tolerance_minutes',
            'recovery_good_readings',
            'missing_reading_threshold_minutes',
        }
        fields = {
            name: form.cleaned_data[name]
            for name in form.changed_data
            if name in allowed
        }
        reason = (request.POST.get('config_change_reason') or '').strip() or (
            'Izmena preko Django admina'
        )
        if fields:
            update_cold_spot_config(
                obj.organization,
                request.user,
                obj,
                reason=reason,
                source=ColdSpotConfigurationEvent.Source.ADMIN,
                **fields,
            )
        if 'is_active' in form.changed_data:
            set_cold_spot_active(
                obj.organization,
                request.user,
                obj,
                is_active=form.cleaned_data['is_active'],
                reason=reason,
            )
        obj.refresh_from_db()


@admin.register(ColdSpotConfigurationEvent)
class ColdSpotConfigurationEventAdmin(admin.ModelAdmin):
    list_display = (
        'occurred_at',
        'event_type',
        'cold_spot',
        'organization',
        'actor',
        'source',
    )
    list_filter = ('organization', 'event_type', 'source')
    search_fields = ('cold_spot__label', 'reason')
    readonly_fields = (
        'organization',
        'cold_spot',
        'event_type',
        'actor',
        'occurred_at',
        'changes',
        'reason',
        'source',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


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


@admin.register(TemperatureDutyObligation)
class TemperatureDutyObligationAdmin(admin.ModelAdmin):
    list_display = (
        'work_date',
        'organization',
        'cold_spot',
        'evidence_mode',
        'evidence_kind',
        'satisfied_reading',
        'accepted_at',
        'exempted_at',
        'exemption_reason',
        'included_at',
        'occurrence',
    )
    list_filter = (
        'organization',
        'work_date',
        'evidence_mode',
        'evidence_kind',
        'exemption_reason',
    )
    readonly_fields = (
        'included_at',
        'satisfied_reading',
        'evidence_kind',
        'accepted_at',
        'evidence_measured_at',
        'evidence_recorded_at',
        'evidence_value_c',
        'evidence_manual_context',
        'evidence_window_start',
        'evidence_window_end',
        'evidence_min_c',
        'evidence_max_c',
        'evidence_is_oor',
        'evidence_is_late',
        'exempted_at',
        'exempted_by',
        'exemption_reason',
        'exemption_detail',
    )
    actions = None

    def has_delete_permission(self, request, obj=None):
        if obj is None:
            return False
        if obj.satisfied_reading_id or obj.exempted_at:
            return False
        return super().has_delete_permission(request, obj)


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

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_locked_duty_evidence():
            return False
        return super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if obj is not None and obj.is_locked_duty_evidence():
            return base + [
                'organization', 'cold_spot', 'work_date', 'value_c', 'min_c', 'max_c',
                'is_within_limits', 'source', 'manual_context', 'recorded_at',
                'measured_at', 'recorded_by',
            ]
        return base

    def delete_queryset(self, request, queryset):
        locked = queryset.filter(satisfied_duty_obligations__isnull=False)
        if locked.exists():
            self.message_user(
                request,
                'Zaključana merenja (t1 dokaz) se ne brišu.',
                level='ERROR',
            )
            return
        super().delete_queryset(request, queryset)

    def delete_model(self, request, obj):
        if obj.is_locked_duty_evidence():
            self.message_user(request, 'Zaključano merenje se ne briše.', level='ERROR')
            return
        super().delete_model(request, obj)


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
    actions = None

    def has_delete_permission(self, request, obj=None):
        return False

    def delete_model(self, request, obj):
        self.message_user(
            request,
            'Korektivna mera se ne briše; zapisi ostaju u istoriji.',
            level='ERROR',
        )

    def delete_queryset(self, request, queryset):
        self.message_user(
            request,
            'Masovno brisanje OB-01 nije dozvoljeno.',
            level='ERROR',
        )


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


@admin.register(TaskSchedulerRun)
class TaskSchedulerRunAdmin(admin.ModelAdmin):
    list_display = (
        'started_at',
        'finished_at',
        'status',
        'as_of_date',
        'organizations_ok',
        'organizations_failed',
        'organizations_total',
        'occurrences_created',
        'obligations_created',
        'incomplete_snapshot_days',
    )
    list_filter = ('status', 'as_of_date')
    readonly_fields = (
        'started_at',
        'finished_at',
        'status',
        'as_of_date',
        'organizations_total',
        'organizations_ok',
        'organizations_failed',
        'occurrences_created',
        'obligations_created',
        'incomplete_snapshot_days',
        'error_summary',
        'holder',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(OrganizationTaskSyncState)
class OrganizationTaskSyncStateAdmin(admin.ModelAdmin):
    list_display = (
        'organization',
        'last_success_date',
        'last_success_at',
        'last_error_at',
    )
    readonly_fields = (
        'organization',
        'last_success_date',
        'last_success_at',
        'last_error',
        'last_error_at',
        'incomplete_snapshot_dates',
    )
    search_fields = ('organization__name',)

    def has_add_permission(self, request):
        return False


@admin.register(TaskSchedulerLock)
class TaskSchedulerLockAdmin(admin.ModelAdmin):
    list_display = ('singleton', 'holder', 'locked_at', 'expires_at')
    readonly_fields = ('singleton', 'holder', 'locked_at', 'expires_at')

    def has_add_permission(self, request):
        return False
