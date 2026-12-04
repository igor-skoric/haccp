from django.contrib import admin

from .models import (
    ClientManagedDocument,
    ClientManagedDocumentVersion,
    DocumentAuditEvent,
    DocumentLibraryCategory,
    DocumentTemplate,
    DocumentVariable,
    DocumentVariableOverride,
    InspectionRecord,
    ManagedDocument,
    ManagedDocumentVersion,
    OrganizationGeneralDocument,
)


@admin.register(DocumentTemplate)
class DocumentTemplateAdmin(admin.ModelAdmin):
    list_display = ('code', 'title', 'kind', 'is_fixed', 'source_filename')
    list_filter = ('kind', 'is_fixed')
    search_fields = ('code', 'title', 'source_filename', 'body')
    readonly_fields = ('code', 'checklist')


@admin.register(InspectionRecord)
class InspectionRecordAdmin(admin.ModelAdmin):
    list_display = ('organization', 'template', 'status', 'created_at', 'completed_at')
    list_filter = ('template', 'status')
    search_fields = ('organization__name', 'template__code', 'remarks')
    readonly_fields = (
        'snapshot',
        'created_at',
        'updated_at',
        'completed_at',
        'completed_by',
    )


@admin.register(OrganizationGeneralDocument)
class OrganizationGeneralDocumentAdmin(admin.ModelAdmin):
    list_display = ('organization', 'slot', 'title', 'original_name', 'uploaded_at')
    list_filter = ('slot',)
    search_fields = ('organization__name', 'title', 'original_name')
    readonly_fields = ('uploaded_at',)


@admin.register(DocumentLibraryCategory)
class DocumentLibraryCategoryAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'sort_order', 'is_active')
    list_filter = ('is_active',)
    search_fields = ('code', 'name')
    prepopulated_fields = {'code': ('name',)}


class ManagedDocumentVersionInline(admin.TabularInline):
    model = ManagedDocumentVersion
    extra = 0
    readonly_fields = ('version_number', 'status', 'original_name', 'created_at', 'created_by')
    fields = ('version_number', 'file', 'status', 'change_note', 'original_name', 'created_at')


@admin.register(ManagedDocument)
class ManagedDocumentAdmin(admin.ModelAdmin):
    list_display = ('code', 'title', 'category', 'status', 'updated_at')
    list_filter = ('status', 'category')
    search_fields = ('code', 'title', 'description')
    readonly_fields = ('created_at', 'updated_at', 'created_by', 'updated_by', 'current_version')
    inlines = [ManagedDocumentVersionInline]


class ClientManagedDocumentVersionInline(admin.TabularInline):
    model = ClientManagedDocumentVersion
    extra = 0
    readonly_fields = ('version_number', 'status', 'original_name', 'created_at', 'company')
    fields = ('version_number', 'file', 'status', 'change_note', 'original_name', 'company')


@admin.register(ClientManagedDocument)
class ClientManagedDocumentAdmin(admin.ModelAdmin):
    list_display = ('title', 'company', 'organization', 'is_active', 'status', 'updated_at')
    list_filter = ('is_active', 'status', 'category')
    search_fields = ('title', 'code', 'company__name')
    readonly_fields = ('created_at', 'updated_at', 'created_by', 'updated_by', 'current_version')
    inlines = [ClientManagedDocumentVersionInline]


@admin.register(DocumentVariable)
class DocumentVariableAdmin(admin.ModelAdmin):
    list_display = ('key', 'label', 'source_kind', 'value_kind', 'is_active', 'sort_order')
    list_filter = ('source_kind', 'value_kind', 'is_active')
    search_fields = ('key', 'label')


@admin.register(DocumentVariableOverride)
class DocumentVariableOverrideAdmin(admin.ModelAdmin):
    list_display = ('variable', 'company', 'library_document', 'client_document', 'updated_at')
    search_fields = ('variable__key', 'value')


@admin.register(DocumentAuditEvent)
class DocumentAuditEventAdmin(admin.ModelAdmin):
    list_display = ('action', 'at', 'actor', 'company', 'entity_type', 'entity_id', 'summary')
    list_filter = ('action',)
    search_fields = ('summary', 'entity_type')
    readonly_fields = (
        'action', 'at', 'actor', 'company', 'entity_type', 'entity_id', 'summary', 'payload',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
