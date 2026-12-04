import os
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models


def general_document_upload_to(instance, filename):
    _, ext = os.path.splitext(filename)
    safe_ext = (ext or '').lower()[:12]
    return f'general/{instance.organization_id}/{instance.slot}/{uuid.uuid4().hex}{safe_ext}'


GENERAL_FILE_EXTENSIONS = ('pdf', 'jpg', 'jpeg', 'png', 'doc', 'docx')


class DocumentTemplate(models.Model):
    class Kind(models.TextChoices):
        HP = 'HP', 'HACCP plan'
        PR = 'PR', 'Procedura'
        UP = 'UP', 'Uputstvo'
        OB = 'OB', 'Obrazac'
        IN = 'IN', 'Inspekcija'

    code = models.CharField('šifra', max_length=12, unique=True)
    kind = models.CharField('vrsta', max_length=2, choices=Kind.choices)
    title = models.CharField('naziv', max_length=200)
    source_filename = models.CharField('izvorni fajl', max_length=255)
    body = models.TextField('tekst', blank=True)
    is_fixed = models.BooleanField('isti za sve', default=True)
    note = models.TextField('napomena', blank=True)
    checklist = models.JSONField('kontrolna lista', blank=True, default=dict)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'code']
        verbose_name = 'šablon dokumenta'
        verbose_name_plural = 'šabloni dokumenata'

    def __str__(self):
        return f'{self.code} {self.title}'


class InspectionRecord(models.Model):
    class Status(models.TextChoices):
        OPEN = 'open', 'U toku'
        DONE = 'done', 'Završena'

    organization = models.ForeignKey(
        'organizations.Organization',
        verbose_name='objekat',
        on_delete=models.CASCADE,
        related_name='inspection_records',
    )
    template = models.ForeignKey(
        DocumentTemplate,
        verbose_name='lista',
        on_delete=models.CASCADE,
        related_name='inspection_records',
    )
    status = models.CharField(
        'status',
        max_length=8,
        choices=Status.choices,
        default=Status.OPEN,
    )
    answers = models.JSONField('odgovori', blank=True, default=dict)
    notes = models.JSONField('napomene', blank=True, default=dict)
    remarks = models.TextField('primedbe i sugestije', blank=True)
    snapshot = models.JSONField('verzija liste', blank=True, default=dict)
    created_at = models.DateTimeField('započeto', auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name='započeo',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='inspection_runs_started',
    )
    updated_at = models.DateTimeField('izmenjeno', auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name='izmenio',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='inspection_updates',
    )
    completed_at = models.DateTimeField('završeno', null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name='završio',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='inspection_runs_completed',
    )

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = 'kontrola'
        verbose_name_plural = 'kontrole'

    def __str__(self):
        return f'{self.template.code} · {self.organization} · {self.get_status_display()}'

    def save(self, *args, **kwargs):
        if self.pk:
            previous = (
                InspectionRecord.objects.filter(pk=self.pk)
                .values(
                    'status',
                    'answers',
                    'notes',
                    'remarks',
                    'snapshot',
                    'completed_at',
                    'completed_by_id',
                    'organization_id',
                    'template_id',
                )
                .first()
            )
            if previous:
                if self.snapshot != previous['snapshot']:
                    raise ValidationError('Verzija liste se ne menja.')
                if previous['status'] == self.Status.DONE and (
                    self.status != self.Status.DONE
                    or self.answers != previous['answers']
                    or self.notes != previous['notes']
                    or self.remarks != previous['remarks']
                    or self.completed_at != previous['completed_at']
                    or self.completed_by_id != previous['completed_by_id']
                    or self.organization_id != previous['organization_id']
                    or self.template_id != previous['template_id']
                ):
                    raise ValidationError('Završena kontrola je zaključana.')
        super().save(*args, **kwargs)


class OrganizationGeneralDocument(models.Model):
    class Slot(models.TextChoices):
        APR = 'apr', 'Rešenje APR'
        CR_SUBJECT = 'cr_subject', 'Potvrda o upisu subjekta u CR'
        CR_OBJECT = 'cr_object', 'Potvrda o upisu objekta u CR'
        DDD = 'ddd', 'Potvrda o izvršenim DDD merama'
        LAB = 'lab', 'Izveštaji o laboratorijskom ispitivanju'
        CUSTOM = 'custom', 'Ostalo'

    FIXED_SLOTS = (
        Slot.APR,
        Slot.CR_SUBJECT,
        Slot.CR_OBJECT,
        Slot.DDD,
        Slot.LAB,
    )

    organization = models.ForeignKey(
        'organizations.Organization',
        verbose_name='objekat',
        on_delete=models.CASCADE,
        related_name='general_documents',
    )
    slot = models.CharField('mesto', max_length=32, choices=Slot.choices)
    title = models.CharField('naziv', max_length=200)
    file = models.FileField(
        'fajl',
        upload_to=general_document_upload_to,
        validators=[FileExtensionValidator(GENERAL_FILE_EXTENSIONS)],
    )
    original_name = models.CharField('izvorni naziv', max_length=255, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name='otpremio',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='general_documents_uploaded',
    )
    uploaded_at = models.DateTimeField('otpremljeno', auto_now_add=True)

    class Meta:
        ordering = ['slot', 'title', '-uploaded_at', '-id']
        verbose_name = 'opšti dokument'
        verbose_name_plural = 'opšti dokumenti'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'slot'],
                condition=~models.Q(slot='custom'),
                name='unique_fixed_general_document_slot',
            ),
        ]

    def __str__(self):
        return f'{self.title} · {self.organization}'

    def clean(self):
        super().clean()
        errors = {}
        title = (self.title or '').strip()
        if self.slot == self.Slot.CUSTOM:
            if not title:
                errors['title'] = 'Upiši naziv dokumenta.'
            else:
                self.title = title
        elif self.slot in {item.value for item in self.FIXED_SLOTS}:
            self.title = self.Slot(self.slot).label
        else:
            errors['slot'] = 'Nepoznato mesto dokumenta.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.file and not self.original_name:
            self.original_name = os.path.basename(getattr(self.file, 'name', '') or '')
        if not kwargs.get('raw'):
            self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        storage = self.file.storage
        name = self.file.name
        result = super().delete(*args, **kwargs)
        if name:
            storage.delete(name)
        return result


# ---------------------------------------------------------------------------
# DOCS-1 — Centralni Document Management System (file-based)
# Odvojeno od DocumentTemplate (katalog / Task Engine), InspectionRecord
# i OrganizationGeneralDocument (fiksni slotovi + custom „Opšti dokumenti“).
# Aktiviran ClientManagedDocument je vidljiv klijentu uz Opšti dokumenti.
# ---------------------------------------------------------------------------

DMS_LIBRARY_EXTENSIONS = ('pdf', 'docx')
DMS_CLIENT_EXTENSIONS = ('pdf', 'docx')


def library_document_upload_to(instance, filename):
    _, ext = os.path.splitext(filename)
    safe_ext = (ext or '').lower()[:12]
    doc_id = getattr(instance, 'document_id', None) or 'new'
    return f'dms/library/{doc_id}/{uuid.uuid4().hex}{safe_ext}'


def client_document_upload_to(instance, filename):
    _, ext = os.path.splitext(filename)
    safe_ext = (ext or '').lower()[:12]
    company_id = getattr(instance, 'company_id', None) or 'x'
    doc_id = getattr(instance, 'document_id', None) or 'new'
    return f'dms/clients/{company_id}/{doc_id}/{uuid.uuid4().hex}{safe_ext}'


class DocumentLifecycleStatus(models.TextChoices):
    """Status verzije / dokumenta — upload ≠ automatsko odobravanje."""

    DRAFT = 'draft', 'Nacrt'
    CURRENT = 'current', 'Važeći'
    PREVIOUS = 'previous', 'Prethodna verzija'
    ARCHIVED = 'archived', 'Arhiviran'


class DocumentLibraryCategory(models.Model):
    """Proširive kategorije centralne biblioteke."""

    code = models.SlugField('šifra', max_length=40, unique=True)
    name = models.CharField('naziv', max_length=120)
    description = models.TextField('opis', blank=True, default='')
    sort_order = models.PositiveSmallIntegerField('redosled', default=0)
    is_active = models.BooleanField('aktivna', default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sort_order', 'name']
        verbose_name = 'kategorija biblioteke'
        verbose_name_plural = 'kategorije biblioteke'

    def __str__(self):
        return self.name


class ManagedDocument(models.Model):
    """Centralni šablon u admin biblioteci (nije klijentski DocumentTemplate)."""

    class TemplateStatus(models.TextChoices):
        DRAFT = 'draft', 'Nacrt'
        ACTIVE = 'active', 'Aktivan'
        ARCHIVED = 'archived', 'Arhiviran'

    code = models.CharField('šifra', max_length=40, unique=True)
    title = models.CharField('naziv', max_length=200)
    category = models.ForeignKey(
        DocumentLibraryCategory,
        verbose_name='kategorija',
        on_delete=models.PROTECT,
        related_name='documents',
    )
    description = models.TextField('opis', blank=True, default='')
    note = models.TextField('napomena', blank=True, default='')
    status = models.CharField(
        'status šablona',
        max_length=16,
        choices=TemplateStatus.choices,
        default=TemplateStatus.DRAFT,
        db_index=True,
    )
    current_version = models.ForeignKey(
        'ManagedDocumentVersion',
        verbose_name='važeća verzija',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    # Opciona veza ka postojećem katalogu — NE menja dodele ni klijentski prikaz.
    catalog_template = models.ForeignKey(
        DocumentTemplate,
        verbose_name='katalog šablon',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='managed_documents',
        help_text='Opciono mapiranje na postojeći DocumentTemplate; bez uticaja na dodele.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='managed_documents_created',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='managed_documents_updated',
    )

    class Meta:
        ordering = ['code', 'title']
        verbose_name = 'bibliotečki dokument'
        verbose_name_plural = 'bibliotečki dokumenti'
        indexes = [
            models.Index(fields=['status', 'category'], name='dms_lib_status_cat'),
        ]

    def __str__(self):
        return f'{self.code} · {self.title}'


class ManagedDocumentVersion(models.Model):
    """Verzija originalnog šablona — nezavisna od klijentskih kopija."""

    document = models.ForeignKey(
        ManagedDocument,
        verbose_name='dokument',
        on_delete=models.CASCADE,
        related_name='versions',
    )
    version_number = models.PositiveIntegerField('broj verzije')
    file = models.FileField(
        'fajl',
        upload_to=library_document_upload_to,
        validators=[FileExtensionValidator(DMS_LIBRARY_EXTENSIONS)],
    )
    original_name = models.CharField('izvorni naziv', max_length=255, blank=True, default='')
    status = models.CharField(
        'status',
        max_length=16,
        choices=DocumentLifecycleStatus.choices,
        default=DocumentLifecycleStatus.DRAFT,
        db_index=True,
    )
    change_note = models.TextField('napomena izmene', blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='managed_document_versions_created',
    )

    class Meta:
        ordering = ['-version_number', '-id']
        verbose_name = 'verzija bibliotečkog dokumenta'
        verbose_name_plural = 'verzije bibliotečkih dokumenata'
        constraints = [
            models.UniqueConstraint(
                fields=['document', 'version_number'],
                name='unique_managed_document_version',
            ),
        ]

    def __str__(self):
        return f'{self.document_id} v{self.version_number}'

    def save(self, *args, **kwargs):
        if self.file and not self.original_name:
            self.original_name = os.path.basename(getattr(self.file, 'name', '') or '')
        return super().save(*args, **kwargs)


class ClientManagedDocument(models.Model):
    """
    Personalizovani dokument klijenta (admin DMS).
    Kada je is_active=True, vidi se klijentu na Opšti dokumenti (read-only).
    """

    company = models.ForeignKey(
        'organizations.Company',
        verbose_name='firma',
        on_delete=models.CASCADE,
        related_name='managed_documents',
    )
    organization = models.ForeignKey(
        'organizations.Organization',
        verbose_name='lokacija',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='managed_documents',
        help_text='Prazno = nivo firme; popunjeno = nivo lokacije.',
    )
    source_document = models.ForeignKey(
        ManagedDocument,
        verbose_name='izvorni šablon',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='client_copies',
        help_text='Šablon iz kog je kopiran; izmene šablona ne prepisuju ovaj zapis.',
    )
    source_version = models.ForeignKey(
        ManagedDocumentVersion,
        verbose_name='izvorna verzija',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='client_copies',
    )
    code = models.CharField('šifra', max_length=40, blank=True, default='')
    title = models.CharField('naziv', max_length=200)
    category = models.ForeignKey(
        DocumentLibraryCategory,
        verbose_name='kategorija',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='client_documents',
    )
    description = models.TextField('opis', blank=True, default='')
    is_active = models.BooleanField(
        'vidljiv klijentu',
        default=False,
        help_text='Aktivacija objavljuje dokument klijentu na Opšti dokumenti (bez Task Engine).',
    )
    status = models.CharField(
        'status',
        max_length=16,
        choices=DocumentLifecycleStatus.choices,
        default=DocumentLifecycleStatus.DRAFT,
        db_index=True,
    )
    current_version = models.ForeignKey(
        'ClientManagedDocumentVersion',
        verbose_name='važeća verzija',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='client_managed_documents_created',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='client_managed_documents_updated',
    )

    class Meta:
        ordering = ['company_id', 'title', '-id']
        verbose_name = 'klijentski dokument (DMS)'
        verbose_name_plural = 'klijentski dokumenti (DMS)'
        indexes = [
            models.Index(fields=['company', 'is_active'], name='dms_cli_co_active'),
            models.Index(fields=['organization', 'status'], name='dms_cli_org_status'),
        ]

    def __str__(self):
        return f'{self.title} · {self.company_id}'

    @property
    def scope_label(self):
        if self.organization_id:
            return 'lokacija'
        return 'firma'

    def clean(self):
        super().clean()
        if self.organization_id and self.company_id:
            if self.organization.company_id != self.company_id:
                raise ValidationError({
                    'organization': 'Lokacija ne pripada izabranoj firmi.',
                })


class ClientManagedDocumentVersion(models.Model):
    """Verzija personalizovanog klijentskog dokumenta — odvojena od biblioteke."""

    document = models.ForeignKey(
        ClientManagedDocument,
        verbose_name='dokument',
        on_delete=models.CASCADE,
        related_name='versions',
    )
    company = models.ForeignKey(
        'organizations.Company',
        verbose_name='firma',
        on_delete=models.CASCADE,
        related_name='managed_document_versions',
        help_text='Denormalizovano radi tenant izolacije pri serve-u fajla.',
    )
    version_number = models.PositiveIntegerField('broj verzije')
    file = models.FileField(
        'fajl',
        upload_to=client_document_upload_to,
        validators=[FileExtensionValidator(DMS_CLIENT_EXTENSIONS)],
    )
    original_name = models.CharField('izvorni naziv', max_length=255, blank=True, default='')
    status = models.CharField(
        'status',
        max_length=16,
        choices=DocumentLifecycleStatus.choices,
        default=DocumentLifecycleStatus.DRAFT,
        db_index=True,
    )
    change_note = models.TextField('napomena izmene', blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='client_managed_document_versions_created',
    )

    class Meta:
        ordering = ['-version_number', '-id']
        verbose_name = 'verzija klijentskog dokumenta'
        verbose_name_plural = 'verzije klijentskih dokumenata'
        constraints = [
            models.UniqueConstraint(
                fields=['document', 'version_number'],
                name='unique_client_managed_document_version',
            ),
        ]

    def __str__(self):
        return f'client:{self.document_id} v{self.version_number}'

    def save(self, *args, **kwargs):
        if self.document_id and not self.company_id:
            self.company_id = self.document.company_id
        if self.file and not self.original_name:
            self.original_name = os.path.basename(getattr(self.file, 'name', '') or '')
        return super().save(*args, **kwargs)


class DocumentVariable(models.Model):
    """
    Extensible registar promenljivih za buduće automatsko popunjavanje.
    Predviđa DOCPROPERTY, placeholdere i dinamičke tabele — bez hardkoda samo na listu.
    """

    class SourceKind(models.TextChoices):
        BUILTIN = 'builtin', 'Ugrađeno'
        CUSTOM = 'custom', 'Prilagođeno'

    class ValueKind(models.TextChoices):
        TEXT = 'text', 'Tekst'
        DATE = 'date', 'Datum'
        TABLE = 'table', 'Tabela'
        DOCPROPERTY = 'docproperty', 'DOCPROPERTY'
        PLACEHOLDER = 'placeholder', 'Placeholder'

    key = models.SlugField('ključ', max_length=80, unique=True)
    label = models.CharField('naziv', max_length=160)
    description = models.TextField('opis', blank=True, default='')
    source_kind = models.CharField(
        'izvor',
        max_length=16,
        choices=SourceKind.choices,
        default=SourceKind.BUILTIN,
    )
    value_kind = models.CharField(
        'tip vrednosti',
        max_length=16,
        choices=ValueKind.choices,
        default=ValueKind.TEXT,
    )
    # Extensible binding: path, docproperty name, placeholder token, table schema…
    binding = models.JSONField(
        'veza / metapodaci',
        blank=True,
        default=dict,
        help_text='npr. {"path":"company.name"}, {"docproperty":"PIB"}, {"placeholder":"{{pib}}"}',
    )
    sort_order = models.PositiveSmallIntegerField('redosled', default=0)
    is_active = models.BooleanField('aktivna', default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sort_order', 'key']
        verbose_name = 'promenljivo polje'
        verbose_name_plural = 'promenljiva polja'

    def __str__(self):
        return f'{self.key} · {self.label}'


class DocumentVariableOverride(models.Model):
    """Custom vrednost promenljive po dokumentu i/ili klijentu."""

    variable = models.ForeignKey(
        DocumentVariable,
        on_delete=models.CASCADE,
        related_name='overrides',
    )
    company = models.ForeignKey(
        'organizations.Company',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='document_variable_overrides',
    )
    library_document = models.ForeignKey(
        ManagedDocument,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='variable_overrides',
    )
    client_document = models.ForeignKey(
        ClientManagedDocument,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='variable_overrides',
    )
    value = models.TextField('vrednost', blank=True, default='')
    binding_override = models.JSONField('override veze', blank=True, default=dict)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='document_variable_overrides_updated',
    )

    class Meta:
        verbose_name = 'override promenljive'
        verbose_name_plural = 'override-i promenljivih'
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(company__isnull=False)
                    | models.Q(library_document__isnull=False)
                    | models.Q(client_document__isnull=False)
                ),
                name='dms_var_override_has_scope',
            ),
        ]

    def __str__(self):
        return f'{self.variable_id} override'


class DocumentAuditEvent(models.Model):
    """Append-only audit trail za DMS admin akcije."""

    class Action(models.TextChoices):
        LIBRARY_CREATE = 'library_create', 'Kreiran šablon'
        LIBRARY_UPDATE = 'library_update', 'Izmenjen šablon'
        LIBRARY_VERSION = 'library_version', 'Nova verzija šablona'
        LIBRARY_ACTIVATE = 'library_activate', 'Aktiviran šablon'
        LIBRARY_ARCHIVE = 'library_archive', 'Arhiviran šablon'
        LIBRARY_VERSION_APPROVE = 'library_version_approve', 'Odobrena verzija šablona'
        LIBRARY_DELETE = 'library_delete', 'Obrisan šablon'
        CLIENT_ASSIGN = 'client_assign', 'Dodeljen iz biblioteke'
        CLIENT_ASSIGN_ALL = 'client_assign_all', 'Dodeljen svim klijentima'
        CLIENT_CREATE = 'client_create', 'Kreiran klijentski dokument'
        CLIENT_UPDATE = 'client_update', 'Izmenjen klijentski dokument'
        CLIENT_VERSION = 'client_version', 'Nova klijentska verzija'
        CLIENT_ACTIVATE = 'client_activate', 'Aktiviran klijentski dokument'
        CLIENT_DEACTIVATE = 'client_deactivate', 'Deaktiviran klijentski dokument'
        CLIENT_ARCHIVE = 'client_archive', 'Arhiviran klijentski dokument'
        VARIABLE_CREATE = 'variable_create', 'Kreirana promenljiva'
        VARIABLE_UPDATE = 'variable_update', 'Izmenjena promenljiva'
        CATEGORY_CREATE = 'category_create', 'Kreirana kategorija'
        DOWNLOAD = 'download', 'Preuzimanje fajla'
        PREVIEW = 'preview', 'Pregled fajla'

    action = models.CharField(max_length=40, choices=Action.choices, db_index=True)
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='document_audit_events',
    )
    company = models.ForeignKey(
        'organizations.Company',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='document_audit_events',
    )
    entity_type = models.CharField(max_length=40, blank=True, default='')
    entity_id = models.PositiveIntegerField(null=True, blank=True)
    summary = models.CharField(max_length=255, blank=True, default='')
    payload = models.JSONField(blank=True, default=dict)

    class Meta:
        ordering = ['-at', '-id']
        verbose_name = 'DMS audit događaj'
        verbose_name_plural = 'DMS audit događaji'
        indexes = [
            models.Index(fields=['entity_type', 'entity_id'], name='dms_audit_entity'),
        ]

    def __str__(self):
        return f'{self.action} · {self.at}'

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.get('raw'):
            raise ValidationError('Audit događaj se ne menja.')
        return super().save(*args, **kwargs)
