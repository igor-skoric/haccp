from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class DayTaskDone(models.Model):
    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='day_tasks_done',
    )
    work_date = models.DateField('datum')
    code = models.SlugField(max_length=40)
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='day_tasks_done',
    )
    done_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'završen zadatak'
        verbose_name_plural = 'završeni zadaci'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'work_date', 'code'],
                name='uniq_day_task_done',
            ),
        ]

    def __str__(self):
        return f'{self.code} · {self.work_date}'


class HygieneCheck(models.Model):
    class Status(models.TextChoices):
        OPEN = 'open', 'U toku'
        DONE = 'done', 'Završeno'

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='hygiene_checks',
    )
    work_date = models.DateField('datum')
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
    )
    note = models.TextField('napomena', blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='hygiene_checks_created',
    )
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='hygiene_checks_completed',
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-work_date', '-created_at']
        verbose_name = 'higijena radnog prostora'
        verbose_name_plural = 'higijena radnog prostora'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'work_date'],
                name='uniq_hygiene_per_org_day',
            ),
        ]

    def __str__(self):
        return f'OB-11 {self.work_date} · {self.organization}'

    @property
    def done_count(self):
        return self.lines.filter(is_done=True).count()

    @property
    def total_count(self):
        return self.lines.count()

    @property
    def required_done_count(self):
        return self.lines.filter(is_required=True, is_done=True).count()

    @property
    def required_total_count(self):
        return self.lines.filter(is_required=True).count()

    @property
    def required_done(self):
        return not self.lines.filter(is_required=True, is_done=False).exists()


class HygieneLine(models.Model):
    class Cadence(models.TextChoices):
        DAILY = 'SP', 'Svakodnevno'
        WEEKLY = 'NP', 'Nedeljno'
        MONTHLY = 'MP', 'Mesečno'

    record = models.ForeignKey(
        HygieneCheck,
        on_delete=models.CASCADE,
        related_name='lines',
    )
    code = models.SlugField(max_length=40)
    label = models.CharField(max_length=200)
    cadence = models.CharField(max_length=2, choices=Cadence.choices)
    is_required = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_done = models.BooleanField(default=False)
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='hygiene_lines_done',
    )

    class Meta:
        ordering = ['sort_order', 'id']
        verbose_name = 'stavka higijene'
        verbose_name_plural = 'stavke higijene'
        constraints = [
            models.UniqueConstraint(
                fields=['record', 'code'],
                name='uniq_hygiene_line_code',
            ),
        ]

    def __str__(self):
        return self.label


class TaskDefinition(models.Model):
    """Katalog obaveze.

    Bez organization = globalni katalog platforme.
    Sa organization = prilagođeni zadatak jednog objekta.
    """

    class Kind(models.TextChoices):
        CONFIRM = 'confirm', 'Potvrda'
        RECORD = 'record', 'Evidencija'
        AUTO = 'auto', 'Automatski'

    class Cadence(models.TextChoices):
        DAILY = 'daily', 'Dnevno'
        WEEKLY = 'weekly', 'Nedeljno'
        MONTHLY = 'monthly', 'Mesečno'
        EVENT = 'event', 'Događaj'

    class NotePolicy(models.TextChoices):
        NONE = 'none', 'Bez napomene'
        OPTIONAL = 'optional', 'Napomena opciona'
        REQUIRED = 'required', 'Napomena obavezna'

    code = models.SlugField('šifra', max_length=64)
    title = models.CharField('naziv', max_length=200)
    kind = models.CharField('vrsta', max_length=16, choices=Kind.choices)
    cadence = models.CharField('ritam', max_length=16, choices=Cadence.choices)
    weekday = models.PositiveSmallIntegerField(
        'dan u nedelji',
        null=True,
        blank=True,
        help_text='0 je ponedeljak, 6 je nedelja. Samo za nedeljni ritam.',
    )
    monthday = models.PositiveSmallIntegerField(
        'dan u mesecu',
        null=True,
        blank=True,
        help_text='Od 1 do 28. Samo za mesečni ritam.',
    )
    due_time = models.TimeField('rok u toku dana', null=True, blank=True)
    appear_time = models.TimeField(
        'vreme pojavljivanja',
        null=True,
        blank=True,
        help_text=(
            'Kad se zadatak prvi put nudi zaposlenima (isti dan kao rok). '
            'Prazno = dostupan od početka perioda (dosadašnje ponašanje).'
        ),
    )
    organization = models.ForeignKey(
        'organizations.Organization',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='custom_task_definitions',
        help_text='Prazno za globalni katalog. Popunjeno = prilagođeni zadatak objekta.',
    )
    note_policy = models.CharField(
        'napomena pri izvršenju',
        max_length=16,
        choices=NotePolicy.choices,
        default=NotePolicy.NONE,
    )
    document = models.ForeignKey(
        'documents.DocumentTemplate',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='task_definitions',
    )
    record_key = models.SlugField(
        'ključ evidencije',
        max_length=40,
        blank=True,
        help_text='hygiene koristi postojeći HygieneCheck. Ostali ključevi čekaju svoj model.',
    )
    hygiene_line_code = models.SlugField(
        'šifra stavke higijene',
        max_length=40,
        blank=True,
        help_text='Kasnija veza nedeljne ili mesečne stavke OB-11. Obrazac se ovde ne menja.',
    )
    auto_key = models.SlugField('ključ automatske provere', max_length=40, blank=True)
    industries = models.ManyToManyField(
        'organizations.Industry',
        blank=True,
        related_name='task_definitions',
    )
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField('aktivna definicija', default=True)

    class Meta:
        ordering = ['sort_order', 'code']
        verbose_name = 'definicija zadatka'
        verbose_name_plural = 'definicije zadataka'
        constraints = [
            models.UniqueConstraint(
                fields=['code'],
                condition=models.Q(organization__isnull=True),
                name='uniq_global_taskdef_code',
            ),
            models.UniqueConstraint(
                fields=['organization', 'code'],
                condition=models.Q(organization__isnull=False),
                name='uniq_org_taskdef_code',
            ),
            models.CheckConstraint(
                name='taskdef_weekday_range',
                condition=models.Q(weekday__isnull=True) | models.Q(weekday__gte=0, weekday__lte=6),
            ),
            models.CheckConstraint(
                name='taskdef_monthday_range',
                condition=models.Q(monthday__isnull=True) | models.Q(monthday__gte=1, monthday__lte=28),
            ),
            models.CheckConstraint(
                name='taskdef_weekly_has_weekday',
                condition=(
                    (models.Q(cadence='weekly') & models.Q(weekday__isnull=False))
                    | (~models.Q(cadence='weekly') & models.Q(weekday__isnull=True))
                ),
            ),
            models.CheckConstraint(
                name='taskdef_monthly_has_monthday',
                condition=(
                    (models.Q(cadence='monthly') & models.Q(monthday__isnull=False))
                    | (~models.Q(cadence='monthly') & models.Q(monthday__isnull=True))
                ),
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def is_custom(self):
        return self.organization_id is not None

    def applies_to_industry(self, industry):
        if self.organization_id is not None:
            return True
        if industry is None or not self.industries.exists():
            return True
        return self.industries.filter(pk=industry.pk).exists()

    def clean(self):
        super().clean()
        if self.organization_id is not None:
            if self.kind != self.Kind.CONFIRM:
                raise ValidationError({'kind': 'Prilagođeni zadatak mora biti potvrda.'})
            if self.record_key or self.auto_key or self.hygiene_line_code:
                raise ValidationError('Prilagođeni zadatak nema evidencioni ili automatski ključ.')
            if self.document_id:
                raise ValidationError({'document': 'Prilagođeni zadatak nije vezan za obrazac.'})
        if self.kind == self.Kind.AUTO and not self.auto_key:
            raise ValidationError({'auto_key': 'Automatski zadatak mora imati ključ provere.'})
        if self.kind == self.Kind.RECORD and not self.record_key:
            raise ValidationError({'record_key': 'Evidencioni zadatak mora imati ključ evidencije.'})
        if self.hygiene_line_code and self.record_key != 'hygiene':
            raise ValidationError({
                'hygiene_line_code': 'Šifra stavke važi samo za evidenciju higijene.',
            })
        if (
            self.appear_time is not None
            and self.due_time is not None
            and self.appear_time > self.due_time
        ):
            raise ValidationError({
                'appear_time': 'Vreme pojavljivanja ne sme biti posle roka izvršavanja.',
            })

    def save(self, *args, **kwargs):
        if not kwargs.get('raw'):
            self.full_clean()
        return super().save(*args, **kwargs)


class TaskDefinitionChecklistItem(models.Model):
    definition = models.ForeignKey(
        TaskDefinition,
        on_delete=models.CASCADE,
        related_name='checklist_items',
    )
    organization = models.ForeignKey(
        'organizations.Organization',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='task_definition_checklist_items',
        help_text=(
            'Prazno = podrazumevana stavka kataloga. '
            'Popunjeno = izmene objekta nad katalogom (npr. t2w/t2m).'
        ),
    )
    label = models.CharField('stavka', max_length=200)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'pk']
        verbose_name = 'stavka checkliste'
        verbose_name_plural = 'stavke checkliste'

    def __str__(self):
        return self.label


class TaskOccurrenceCheckItem(models.Model):
    occurrence = models.ForeignKey(
        'TaskOccurrence',
        on_delete=models.CASCADE,
        related_name='check_items',
    )
    label = models.CharField('stavka', max_length=200)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_done = models.BooleanField(default=False)

    class Meta:
        ordering = ['sort_order', 'pk']
        verbose_name = 'izvršena stavka checkliste'
        verbose_name_plural = 'izvršene stavke checkliste'

    def __str__(self):
        return self.label


class OrganizationTask(models.Model):
    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='organization_tasks',
    )
    definition = models.ForeignKey(
        TaskDefinition,
        on_delete=models.PROTECT,
        related_name='organization_tasks',
    )
    enabled = models.BooleanField(
        'uključen',
        default=True,
        help_text='Gašenje i ponovno uključivanje ide kroz snimanje ovog reda. Tako ostaje period neaktivnosti.',
    )
    active_from = models.DateField(
        'važi od',
        help_text='Dan od kog ova obaveza važi. Raniji periodi se ne prave.',
    )
    weekday = models.PositiveSmallIntegerField('dan u nedelji', null=True, blank=True)
    monthday = models.PositiveSmallIntegerField('dan u mesecu', null=True, blank=True)
    due_time = models.TimeField('rok u toku dana', null=True, blank=True)
    appear_time = models.TimeField(
        'vreme pojavljivanja',
        null=True,
        blank=True,
        help_text='Override nad definicijom. Prazno = vrednost sa definicije.',
    )
    checklist_override = models.BooleanField(
        'sopstvena checklista',
        default=False,
        help_text=(
            'Za katalog (npr. t2w/t2m): objekat koristi sopstvene stavke umesto podrazumevanih. '
            'Prazna lista ostaje prazna i ne vraća se na katalog.'
        ),
    )

    class Meta:
        ordering = ['definition__sort_order', 'definition__code']
        verbose_name = 'zadatak objekta'
        verbose_name_plural = 'zadaci objekta'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'definition'],
                name='uniq_org_task_definition',
            ),
            models.CheckConstraint(
                name='orgtask_weekday_range',
                condition=models.Q(weekday__isnull=True) | models.Q(weekday__gte=0, weekday__lte=6),
            ),
            models.CheckConstraint(
                name='orgtask_monthday_range',
                condition=models.Q(monthday__isnull=True) | models.Q(monthday__gte=1, monthday__lte=28),
            ),
        ]
        indexes = [
            models.Index(fields=['organization', 'enabled'], name='orgtask_org_enabled'),
        ]

    def __str__(self):
        return f'{self.definition.code} · {self.organization}'

    def clean(self):
        super().clean()
        cadence = self.definition.cadence
        if self.weekday is not None and cadence != TaskDefinition.Cadence.WEEKLY:
            raise ValidationError({'weekday': 'Dan u nedelji važi samo za nedeljni ritam.'})
        if self.monthday is not None and cadence != TaskDefinition.Cadence.MONTHLY:
            raise ValidationError({'monthday': 'Dan u mesecu važi samo za mesečni ritam.'})

    def save(self, *args, **kwargs):
        raw = kwargs.get('raw')
        previous = None
        creating = self.pk is None
        if self.pk and not raw:
            previous = (
                OrganizationTask.objects
                .filter(pk=self.pk)
                .values('enabled', 'active_from', 'weekday', 'monthday', 'due_time', 'appear_time')
                .first()
            )
        if self.active_from is None:
            self.active_from = task_clock_date()
        if not raw:
            self.full_clean()
        super().save(*args, **kwargs)
        if raw:
            return
        previous_enabled = None if previous is None else previous.get('enabled')
        _sync_task_activation(self, previous_enabled)
        schedule_changed = creating or previous is None or any(
            previous.get(field) != getattr(self, field)
            for field in ('enabled', 'active_from', 'weekday', 'monthday', 'due_time', 'appear_time')
        )
        if schedule_changed:
            from ops.scheduling import invalidate_task_sync_watermark
            invalidate_task_sync_watermark(self.organization)


class OrganizationTaskActivation(models.Model):
    """Period u kom je obaveza bila uključena.

    Jedan datum nije dovoljan: između gašenja i ponovnog uključivanja
    ne sme nastati propuštena pojava.
    """

    organization_task = models.ForeignKey(
        OrganizationTask,
        on_delete=models.CASCADE,
        related_name='activations',
    )
    started_on = models.DateField('aktivno od')
    ended_on = models.DateField(
        'aktivno do',
        null=True,
        blank=True,
        help_text='Prazno znači da je obaveza i dalje uključena. Dan gašenja ostaje u periodu.',
    )

    class Meta:
        ordering = ['started_on', 'pk']
        verbose_name = 'period aktivacije'
        verbose_name_plural = 'periodi aktivacije'
        constraints = [
            models.CheckConstraint(
                name='taskact_end_after_start',
                condition=models.Q(ended_on__isnull=True) | models.Q(ended_on__gte=models.F('started_on')),
            ),
            models.UniqueConstraint(
                fields=['organization_task'],
                condition=models.Q(ended_on__isnull=True),
                name='uniq_open_task_activation',
            ),
        ]

    def __str__(self):
        end = self.ended_on.isoformat() if self.ended_on else '…'
        return f'{self.organization_task_id} · {self.started_on} – {end}'


class TaskOccurrence(models.Model):
    class Status(models.TextChoices):
        OPEN = 'open', 'Otvoreno'
        DONE = 'done', 'Završeno'
        MISSED = 'missed', 'Propušteno'
        CANCELLED = 'cancelled', 'Otkazano'

    class Result(models.TextChoices):
        PASSED = 'passed', 'Odgovara'
        FAILED = 'failed', 'Ne odgovara'
        NOT_APPLICABLE = 'not_applicable', 'Nije primenljivo'

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='task_occurrences',
    )
    organization_task = models.ForeignKey(
        OrganizationTask,
        on_delete=models.PROTECT,
        related_name='occurrences',
    )
    cadence = models.CharField(
        'ritam pojave',
        max_length=16,
        choices=TaskDefinition.Cadence.choices,
        help_text='Snimak ritma. Periodične pojave su jedinstvene po objektu, definiciji i periodu.',
    )
    period_start = models.DateField('početak perioda')
    period_end = models.DateField('kraj perioda')
    due_at = models.DateTimeField('rok', null=True, blank=True)
    appear_at = models.DateTimeField(
        'pojavljuje se',
        null=True,
        blank=True,
        help_text=(
            'Snimak vremena dostupnosti za ovu pojavu. '
            'Prazno = dostupno od period_start (nasleđeno ponašanje).'
        ),
    )
    status = models.CharField(
        'status izvršenja',
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
    )
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='task_occurrences_done',
    )
    done_at = models.DateTimeField('završeno', null=True, blank=True)
    result = models.CharField(
        'rezultat kontrole',
        max_length=20,
        choices=Result.choices,
        null=True,
        blank=True,
        help_text='Ne zavisi od statusa. Negativan rezultat i dalje može biti izvršena kontrola.',
    )
    note = models.TextField('napomena', blank=True)
    hygiene_check = models.ForeignKey(
        HygieneCheck,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='task_occurrences',
    )
    legacy_day_task_id = models.PositiveIntegerField(
        'izvorni dnevni zapis',
        null=True,
        blank=True,
        unique=True,
        help_text='DayTaskDone.pk prenet migracijom. Služi da se isti zapis ne prenese dva puta.',
    )
    checklist_snapshotted = models.BooleanField(
        'checklist snimljen',
        default=False,
        help_text=(
            'True = snapshot formiran pri create (ili legacy backfill). '
            'Namerno prazna lista ostaje prazna; šablon se više ne čita. '
            'False + bez stavki = stari OPEN pre snapshot-at-create.'
        ),
    )

    class Meta:
        ordering = ['-period_start', 'organization_task_id', 'id']
        verbose_name = 'pojava zadatka'
        verbose_name_plural = 'pojave zadataka'
        constraints = [
            models.CheckConstraint(
                name='taskocc_period_order',
                condition=models.Q(period_end__gte=models.F('period_start')),
            ),
            models.UniqueConstraint(
                fields=['organization', 'organization_task', 'period_start'],
                condition=models.Q(cadence__in=['daily', 'weekly', 'monthly']),
                name='uniq_periodic_task_occurrence',
            ),
        ]
        indexes = [
            models.Index(fields=['organization', 'status', 'period_start'], name='taskocc_org_status_period'),
        ]

    def __str__(self):
        return f'{self.organization_task.definition.code} · {self.period_start}'

    def clean(self):
        super().clean()
        errors = {}
        if self.organization_task_id and self.organization_id:
            if self.organization_task.organization_id != self.organization_id:
                errors['organization'] = 'Pojava mora pripadati objektu svog zadatka.'
        if self.hygiene_check_id and self.organization_id:
            if self.hygiene_check.organization_id != self.organization_id:
                errors['hygiene_check'] = 'Higijena mora pripadati istom objektu.'
        if self.period_start and self.period_end and self.period_end < self.period_start:
            errors['period_end'] = 'Kraj perioda ne može biti pre početka.'
        if self.status == self.Status.DONE and self.done_at is None:
            errors['done_at'] = 'Završena pojava mora imati vreme izvršenja.'
        if (
            self.appear_at is not None
            and self.due_at is not None
            and self.appear_at > self.due_at
        ):
            errors['appear_at'] = 'Vreme pojavljivanja ne sme biti posle roka.'
        if self.status == self.Status.CANCELLED:
            if self.done_at is not None or self.done_by_id is not None:
                errors['status'] = 'Otkazana pojava ne sme imati izvršioca.'
            if self.result in (self.Result.PASSED, self.Result.FAILED):
                errors['result'] = 'Otkazana pojava ne sme imati ishod kontrole.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not kwargs.get('raw'):
            if self.organization_task_id and not self.cadence:
                self.cadence = self.organization_task.definition.cadence
            self.full_clean()
        return super().save(*args, **kwargs)


class TaskMissedHandling(models.Model):
    """Obrada propuštene pojave — ne menja TaskOccurrence.status (ostaje MISSED).

    Stanja: bez objašnjenja (nema reda) → explained (čeka pregled) → reviewed.
    „Razmotreno“ nije isto što i izvršenje.
    """

    occurrence = models.OneToOneField(
        TaskOccurrence,
        on_delete=models.CASCADE,
        related_name='missed_handling',
    )
    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='task_missed_handlings',
    )
    reason = models.TextField('razlog propuštanja')
    follow_up = models.TextField('naknadno preduzeto', blank=True)
    explained_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='task_missed_explanations',
    )
    explained_at = models.DateTimeField('evidentirano')
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='task_missed_reviews',
    )
    reviewed_at = models.DateTimeField('pregledano', null=True, blank=True)
    review_note = models.TextField('napomena pregleda', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'obrada propusta'
        verbose_name_plural = 'obrade propusta'
        indexes = [
            models.Index(
                fields=['organization', 'explained_at'],
                name='missedhdl_org_explained',
            ),
        ]

    def __str__(self):
        return f'Propust #{self.occurrence_id}'

    @property
    def is_reviewed(self):
        return self.reviewed_at is not None and self.reviewed_by_id is not None

    @property
    def handling_status(self):
        if self.is_reviewed:
            return 'reviewed'
        return 'explained'

    def clean(self):
        super().clean()
        errors = {}
        if self.occurrence_id and self.organization_id:
            if self.occurrence.organization_id != self.organization_id:
                errors['organization'] = 'Obrada mora pripadati objektu pojave.'
        if self.occurrence_id and self.occurrence.status != TaskOccurrence.Status.MISSED:
            errors['occurrence'] = 'Obrada važi samo za propuštenu pojavu.'
        if not (self.reason or '').strip():
            errors['reason'] = 'Upiši razlog propuštanja.'
        if self.reviewed_at and self.reviewed_by_id is None:
            errors['reviewed_by'] = 'Pregled mora imati odgovorno lice.'
        if self.reviewed_by_id and self.reviewed_at is None:
            errors['reviewed_at'] = 'Pregled mora imati vreme.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not kwargs.get('raw'):
            self.full_clean()
        return super().save(*args, **kwargs)


class TaskMissedEvent(models.Model):
    """Append-only audit događaja obrade propusta."""

    class EventType(models.TextChoices):
        EXPLAINED = 'explained', 'Objašnjenje'
        UPDATED = 'updated', 'Izmena objašnjenja'
        REVIEWED = 'reviewed', 'Pregled'

    handling = models.ForeignKey(
        TaskMissedHandling,
        on_delete=models.CASCADE,
        related_name='events',
    )
    occurrence = models.ForeignKey(
        TaskOccurrence,
        on_delete=models.CASCADE,
        related_name='missed_events',
    )
    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='task_missed_events',
    )
    event_type = models.CharField(max_length=16, choices=EventType.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='task_missed_events',
    )
    at = models.DateTimeField(auto_now_add=True)
    payload = models.JSONField('podaci', blank=True, default=dict)

    class Meta:
        ordering = ['at', 'id']
        verbose_name = 'događaj propusta'
        verbose_name_plural = 'događaji propusta'

    def __str__(self):
        return f'{self.get_event_type_display()} · propust #{self.occurrence_id}'

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.get('raw'):
            raise ValidationError('Istorija obrade propusta se ne menja.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Istorija obrade propusta se ne briše.')


class GoodsReceipt(models.Model):
    """Jedan list OB-15. Završetak i verifikacija su odvojene radnje.

    Tok završetka i verifikacije je u ops.receiving. Model ne da da se
    gotov zapis prepravi.
    """

    class Status(models.TextChoices):
        OPEN = 'open', 'U toku'
        DONE = 'done', 'Završeno'
        CANCELLED = 'cancelled', 'Otkazano'

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='goods_receipts',
    )
    received_on = models.DateField('datum prijema')
    status = models.CharField(
        'status izvršenja',
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='goods_receipts_created',
    )
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='goods_receipts_completed',
    )
    completed_at = models.DateTimeField('završeno', null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='goods_receipts_cancelled',
    )
    cancelled_at = models.DateTimeField('otkazano', null=True, blank=True)
    cancellation_reason = models.CharField(
        'razlog otkazivanja',
        max_length=255,
        blank=True,
    )
    task_occurrence = models.OneToOneField(
        TaskOccurrence,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='goods_receipt',
    )
    verified_on = models.DateField('datum verifikacije', null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='goods_receipts_verified',
    )
    verifier_role = models.CharField('funkcija', max_length=120, blank=True)
    verified_at = models.DateTimeField('vreme verifikacije', null=True, blank=True)

    class Meta:
        ordering = ['-received_on', '-id']
        verbose_name = 'prijem sirovina'
        verbose_name_plural = 'prijemi sirovina'
        indexes = [
            models.Index(fields=['organization', 'received_on'], name='goodsreceipt_org_date'),
        ]

    def __str__(self):
        return f'OB-15 {self.received_on} · {self.organization}'

    def control_result(self):
        """Ishod robe za završen prijem. Otkazan prijem nema ishod kontrole."""
        if not self.pk or self.status == self.Status.CANCELLED:
            return None
        lines = list(self.lines.all())
        if not lines or any(not line.is_complete() for line in lines):
            return None
        failed = any(
            line.visual_check == GoodsReceiptLine.Check.NOT_OK
            or line.product_safety == GoodsReceiptLine.Check.NOT_OK
            for line in lines
        )
        if failed:
            return TaskOccurrence.Result.FAILED
        return TaskOccurrence.Result.PASSED

    def clean(self):
        super().clean()
        errors = {}
        if self.task_occurrence_id and self.organization_id:
            if self.task_occurrence.organization_id != self.organization_id:
                errors['task_occurrence'] = 'Prijem i zadatak moraju pripadati istom objektu.'
        if self.status == self.Status.DONE:
            if self.completed_by_id is None:
                errors['completed_by'] = 'Završen prijem mora imati izvršioca.'
            if self.completed_at is None:
                errors['completed_at'] = 'Završen prijem mora imati vreme završetka.'
            if self.control_result() is None:
                errors['status'] = 'Završen prijem mora imati potpuno popunjene stavke.'
        if self.status == self.Status.CANCELLED:
            if self.cancelled_by_id is None:
                errors['cancelled_by'] = 'Otkazan prijem mora imati ko je otkazao.'
            if self.cancelled_at is None:
                errors['cancelled_at'] = 'Otkazan prijem mora imati vreme otkazivanja.'
            if self.completed_by_id is not None or self.completed_at is not None:
                errors['status'] = 'Otkazan prijem ne sme biti označen kao završen.'
        if self._verification_started():
            if self.status != self.Status.DONE:
                errors['verified_by'] = 'Verifikacija važi samo za završen prijem.'
            elif not self._verification_complete():
                errors['verified_by'] = 'Verifikacija se upisuje cela: datum, lice, funkcija i vreme.'
            elif self.verified_by_id == self.completed_by_id:
                errors['verified_by'] = 'Izvršilac ne može da verifikuje sopstveni prijem.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not kwargs.get('raw'):
            self._reject_locked_changes()
            self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.status in (self.Status.DONE, self.Status.CANCELLED):
            raise ValidationError('Završen ili otkazan prijem se ne briše.')
        return super().delete(*args, **kwargs)

    def _verification_started(self):
        return any((
            self.verified_on,
            self.verified_by_id,
            (self.verifier_role or '').strip(),
            self.verified_at,
        ))

    def _verification_complete(self):
        return all((
            self.verified_on,
            self.verified_by_id,
            (self.verifier_role or '').strip(),
            self.verified_at,
        ))

    def _reject_locked_changes(self):
        if not self.pk:
            return
        previous = GoodsReceipt.objects.filter(pk=self.pk).first()
        if previous is None:
            return
        if previous.status == self.Status.CANCELLED:
            if self.status != self.Status.CANCELLED:
                raise ValidationError('Otkazan prijem se ne otvara ponovo.')
            changed = (
                previous.organization_id != self.organization_id
                or previous.received_on != self.received_on
                or previous.created_by_id != self.created_by_id
                or previous.completed_by_id != self.completed_by_id
                or previous.completed_at != self.completed_at
                or previous.cancelled_by_id != self.cancelled_by_id
                or previous.cancelled_at != self.cancelled_at
                or (previous.cancellation_reason or '') != (self.cancellation_reason or '')
                or previous.task_occurrence_id != self.task_occurrence_id
                or previous.verified_on != self.verified_on
                or previous.verified_by_id != self.verified_by_id
                or (previous.verifier_role or '') != (self.verifier_role or '')
                or previous.verified_at != self.verified_at
            )
            if changed:
                raise ValidationError('Otkazan prijem se ne menja.')
            return
        if previous.status != self.Status.DONE:
            return
        if self.status != self.Status.DONE:
            raise ValidationError('Završen prijem se ne otvara ponovo.')
        frozen = (
            previous.organization_id != self.organization_id
            or previous.received_on != self.received_on
            or previous.created_by_id != self.created_by_id
            or previous.completed_by_id != self.completed_by_id
            or previous.completed_at != self.completed_at
            or previous.task_occurrence_id != self.task_occurrence_id
            or previous.cancelled_by_id != self.cancelled_by_id
            or previous.cancelled_at != self.cancelled_at
            or (previous.cancellation_reason or '') != (self.cancellation_reason or '')
        )
        if frozen:
            raise ValidationError('Završen prijem se ne menja.')
        if previous._verification_started():
            changed = (
                previous.verified_on != self.verified_on
                or previous.verified_by_id != self.verified_by_id
                or (previous.verifier_role or '') != (self.verifier_role or '')
                or previous.verified_at != self.verified_at
            )
            if changed:
                raise ValidationError('Verifikacija završenog prijema se ne menja.')


class GoodsReceiptLine(models.Model):
    class Check(models.TextChoices):
        OK = 'ok', 'Ispravno'
        NOT_OK = 'not_ok', 'Nije ispravno'

    goods_receipt = models.ForeignKey(
        GoodsReceipt,
        on_delete=models.CASCADE,
        related_name='lines',
    )
    sort_order = models.PositiveSmallIntegerField('redosled', default=0)
    raw_material = models.CharField('sirovina', max_length=200, blank=True)
    manufacturer = models.CharField('proizvođač', max_length=200, blank=True)
    lot_number = models.CharField('LOT broj', max_length=120, blank=True)
    quantity = models.CharField('količina', max_length=80, blank=True)
    visual_check = models.CharField(
        'vizuelna kontrola',
        max_length=16,
        choices=Check.choices,
        blank=True,
    )
    product_safety = models.CharField(
        'bezbednost proizvoda',
        max_length=16,
        choices=Check.choices,
        blank=True,
    )
    note = models.TextField('napomena', blank=True)

    class Meta:
        ordering = ['sort_order', 'id']
        verbose_name = 'stavka prijema'
        verbose_name_plural = 'stavke prijema'
        constraints = [
            models.CheckConstraint(
                name='goodsline_visual_check',
                condition=models.Q(visual_check__in=['', 'ok', 'not_ok']),
            ),
            models.CheckConstraint(
                name='goodsline_product_safety',
                condition=models.Q(product_safety__in=['', 'ok', 'not_ok']),
            ),
        ]

    def __str__(self):
        return self.raw_material or 'Stavka prijema'

    def is_complete(self):
        return bool(
            (self.raw_material or '').strip()
            and (self.manufacturer or '').strip()
            and (self.lot_number or '').strip()
            and (self.quantity or '').strip()
            and self.visual_check in (self.Check.OK, self.Check.NOT_OK)
            and self.product_safety in (self.Check.OK, self.Check.NOT_OK)
        )

    def save(self, *args, **kwargs):
        if not kwargs.get('raw'):
            self._reject_locked_receipt()
            self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.goods_receipt_id and self.goods_receipt.status != GoodsReceipt.Status.OPEN:
            raise ValidationError('Stavka zaključanog prijema se ne briše.')
        return super().delete(*args, **kwargs)

    def _reject_locked_receipt(self):
        receipt_ids = []
        if self.pk:
            previous_id = (
                GoodsReceiptLine.objects.filter(pk=self.pk)
                .values_list('goods_receipt_id', flat=True)
                .first()
            )
            if previous_id:
                receipt_ids.append(previous_id)
        if self.goods_receipt_id:
            receipt_ids.append(self.goods_receipt_id)
        if GoodsReceipt.objects.filter(
            pk__in=receipt_ids,
        ).exclude(status=GoodsReceipt.Status.OPEN).exists():
            raise ValidationError('Stavka zaključanog prijema se ne menja.')


class ColdSpot(models.Model):
    """Merna pozicija (OB-10). Ručni unos sada; IoT sonda kasnije."""

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='cold_spots',
    )
    room = models.ForeignKey(
        'organizations.Room',
        verbose_name='prostorija',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='cold_spots',
    )
    group_name = models.CharField('grupa', max_length=80, blank=True, default='')
    label = models.CharField('mesto', max_length=80)
    description = models.TextField('opis', blank=True, default='')
    device_id = models.CharField(
        'ID uređaja',
        max_length=64,
        blank=True,
        default='',
        help_text=(
            'Prazno: pozicija se meri samo ručno. '
            'Popunjeno: isti ručni unos ostaje, a kasniji prijem sa uređaja ide na ovaj ID.'
        ),
    )
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    # None = koristi OrganizationSettings.temp_min_c / temp_max_c
    temp_min_c = models.DecimalField(
        'donja granica (°C)',
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
    )
    temp_max_c = models.DecimalField(
        'gornja granica (°C)',
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
    )
    # Priprema za budući AlarmEpisode / IoT — ne aktivira offline alarme dok je monitoring_enabled=False
    monitoring_enabled = models.BooleanField('automatski monitoring', default=False)
    expected_interval_minutes = models.PositiveSmallIntegerField(
        'očekivani interval merenja (min)',
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(180)],
    )
    alarm_tolerance_minutes = models.PositiveSmallIntegerField(
        'tolerancija odstupanja pre alarma (min)',
        default=10,
        validators=[MinValueValidator(0), MaxValueValidator(180)],
    )
    recovery_good_readings = models.PositiveSmallIntegerField(
        'uzastopna dobra merenja za oporavak',
        default=2,
        validators=[MinValueValidator(1), MaxValueValidator(20)],
    )
    missing_reading_threshold_minutes = models.PositiveSmallIntegerField(
        'prag nedostajućih očitavanja (min)',
        default=15,
        validators=[MinValueValidator(1), MaxValueValidator(180)],
    )

    class Meta:
        ordering = ['sort_order', 'id']
        verbose_name = 'merna tačka'
        verbose_name_plural = 'merne tačke'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'group_name', 'label'],
                name='uniq_cold_spot_place',
            ),
            models.UniqueConstraint(
                fields=['organization', 'device_id'],
                condition=~models.Q(device_id=''),
                name='uniq_cold_spot_device',
            ),
            models.CheckConstraint(
                name='coldspot_limits_both_or_neither',
                condition=(
                    models.Q(temp_min_c__isnull=True, temp_max_c__isnull=True)
                    | models.Q(temp_min_c__isnull=False, temp_max_c__isnull=False)
                ),
            ),
            models.CheckConstraint(
                name='coldspot_min_lt_max',
                condition=(
                    models.Q(temp_min_c__isnull=True)
                    | models.Q(temp_max_c__isnull=True)
                    | models.Q(temp_min_c__lt=models.F('temp_max_c'))
                ),
            ),
        ]

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        room_name = ''
        if self.room_id:
            room_name = self.room.name
        elif self.group_name:
            room_name = self.group_name
        if room_name and room_name != self.label:
            return f'{room_name} · {self.label}'
        return self.label

    @property
    def has_device(self):
        return bool((self.device_id or '').strip())

    def clean(self):
        super().clean()
        errors = {}
        if self.room_id and self.organization_id and self.room.organization_id != self.organization_id:
            errors['room'] = 'Prostorija ne pripada ovoj lokaciji.'
        if self.room_id:
            self.group_name = self.room.name
        if (self.temp_min_c is None) ^ (self.temp_max_c is None):
            errors['temp_max_c'] = 'Upiši obe granice ili ostavi prazno za podrazumevane.'
        elif self.temp_min_c is not None and self.temp_max_c is not None:
            if self.temp_min_c >= self.temp_max_c:
                errors['temp_max_c'] = 'Gornja granica mora biti viša od donje.'
        if errors:
            raise ValidationError(errors)


class ColdSpotThresholdAudit(models.Model):
    """Sledljivost promene temperaturnih pragova merne pozicije."""

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='cold_spot_threshold_audits',
    )
    cold_spot = models.ForeignKey(
        ColdSpot,
        on_delete=models.CASCADE,
        related_name='threshold_audits',
    )
    old_min_c = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    old_max_c = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    new_min_c = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    new_max_c = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='cold_spot_threshold_audits',
    )
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-changed_at', '-id']
        verbose_name = 'izmena granica merne tačke'
        verbose_name_plural = 'izmene granica mernih tačaka'

    def __str__(self):
        return f'{self.cold_spot} · {self.changed_at}'


class ColdSpotConfigurationEventQuerySet(models.QuerySet):
    """B8C: append-only — ORM update/delete zabranjeni."""

    def update(self, **kwargs):
        raise ValidationError('Istorija konfiguracije merne pozicije se ne menja.')

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError('Istorija konfiguracije merne pozicije se ne menja.')

    def delete(self):
        raise ValidationError('Istorija konfiguracije merne pozicije se ne briše.')

    def unsafe_hard_delete(self):
        return super().delete()


class ColdSpotConfigurationEvent(models.Model):
    """Append-only istorija konfiguracije ColdSpot merne pozicije (B8C)."""

    class EventType(models.TextChoices):
        CREATED = 'created', 'Kreiranje'
        ACTIVATED = 'activated', 'Aktiviranje'
        DEACTIVATED = 'deactivated', 'Deaktiviranje'
        UPDATED = 'updated', 'Izmena konfiguracije'
        BASELINE = 'baseline', 'Početno stanje audita'

    class Source(models.TextChoices):
        USER = 'user', 'Korisnik'
        SYSTEM = 'system', 'Sistem'
        ADMIN = 'admin', 'Django admin'

    objects = ColdSpotConfigurationEventQuerySet.as_manager()

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='cold_spot_configuration_events',
    )
    cold_spot = models.ForeignKey(
        ColdSpot,
        on_delete=models.CASCADE,
        related_name='configuration_events',
    )
    event_type = models.CharField(max_length=32, choices=EventType.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='cold_spot_configuration_events',
    )
    occurred_at = models.DateTimeField('vreme')
    changes = models.JSONField('promene', blank=True, default=dict)
    reason = models.TextField('razlog', blank=True, default='')
    source = models.CharField(
        max_length=16,
        choices=Source.choices,
        default=Source.USER,
    )

    class Meta:
        ordering = ['-occurred_at', '-pk']
        verbose_name = 'dogadjaj konfiguracije merne pozicije'
        verbose_name_plural = 'dogadjaji konfiguracije mernih pozicija'
        indexes = [
            models.Index(
                fields=['organization', 'cold_spot', '-occurred_at'],
                name='coldspot_cfg_org_spot_at',
            ),
        ]

    def __str__(self):
        return f'{self.event_type} · {self.cold_spot_id} · {self.occurred_at}'

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.get('raw'):
            raise ValidationError('Istorija konfiguracije merne pozicije se ne menja.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Istorija konfiguracije merne pozicije se ne briše.')


class TemperatureDutyObligationQuerySet(models.QuerySet):
    """B8B.1: zaključan dokaz / odobreno izuzeće se ne menja kroz ORM update/delete.

    Legitimno prvo prihvatanje i prvo izuzeće koriste filter(...__isnull=True).update(...).
    Direktan SQL nije pokriven.
    """

    _EVIDENCE_FIELDS = frozenset({
        'satisfied_reading',
        'satisfied_reading_id',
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
    })
    _EXEMPTION_FIELDS = frozenset({
        'exempted_at',
        'exempted_by',
        'exempted_by_id',
        'exemption_reason',
        'exemption_detail',
    })

    def update(self, **kwargs):
        touching_ev = self._EVIDENCE_FIELDS.intersection(kwargs)
        touching_ex = self._EXEMPTION_FIELDS.intersection(kwargs)
        if touching_ev and self.filter(satisfied_reading__isnull=False).exists():
            raise ValidationError('Zaključani dokaz dnevne obaveze se ne menja.')
        if touching_ev and self.filter(exempted_at__isnull=False).exists():
            raise ValidationError('Izuzeta obaveza ne prima merenje kao dokaz.')
        if touching_ex and self.filter(exempted_at__isnull=False).exists():
            raise ValidationError('Odobreno izuzeće se ne menja.')
        if touching_ex and self.filter(satisfied_reading__isnull=False).exists():
            raise ValidationError('Obaveza sa zaključanim dokazom ne može se izuzeti ovim putem.')
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        field_names = {
            (f if isinstance(f, str) else getattr(f, 'name', f))
            for f in fields
        }
        pks = [obj.pk for obj in objs if getattr(obj, 'pk', None)]
        if not pks:
            return super().bulk_update(objs, fields, batch_size=batch_size)
        qs = TemperatureDutyObligation.objects.filter(pk__in=pks)
        if self._EVIDENCE_FIELDS.intersection(field_names) and qs.filter(
            satisfied_reading__isnull=False,
        ).exists():
            raise ValidationError('Zaključani dokaz dnevne obaveze se ne menja.')
        if self._EXEMPTION_FIELDS.intersection(field_names) and qs.filter(
            exempted_at__isnull=False,
        ).exists():
            raise ValidationError('Odobreno izuzeće se ne menja.')
        return super().bulk_update(objs, fields, batch_size=batch_size)

    def delete(self):
        if self.filter(
            models.Q(satisfied_reading__isnull=False) | models.Q(exempted_at__isnull=False)
        ).exists():
            raise ValidationError(
                'Obaveza sa zaključanim dokazom ili izuzećem se ne briše.'
            )
        return super().delete()

    def unsafe_hard_delete(self):
        """Samo test/dev wipe (zaobilazi ORM zaštitu)."""
        return super().delete()


class TemperatureDutyObligation(models.Model):
    """Dnevni snimak obavezne merne pozicije za t1.

    Deaktivacija pozicije ne briše red. evidence_mode se zamrzava pri kreiranju.
    Prvi validan dokaz se trajno zaključava (satisfied_reading + snimak); kasnija
    merenja ne zamenjuju dokaz dnevne kontrole.
    """

    objects = TemperatureDutyObligationQuerySet.as_manager()

    class EvidenceMode(models.TextChoices):
        MANUAL = 'manual', 'Ručno'
        SENSOR = 'sensor', 'Senzor'

    class EvidenceKind(models.TextChoices):
        MANUAL = 'manual', 'Ručno'
        SENSOR = 'sensor', 'Senzor'
        BACKUP_MANUAL = 'backup_manual', 'Rezervno ručno'

    class ExemptionReason(models.TextChoices):
        TEMPORARILY_UNUSED = 'temporarily_unused', 'Uređaj privremeno nije u upotrebi'
        REMOVED = 'removed', 'Uređaj uklonjen iz objekta'
        BROKEN_RELOCATED = (
            'broken_relocated',
            'Uređaj pokvaren i namirnice premeštene',
        )
        OTHER = 'other', 'Drugi opravdani razlog'

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='temperature_duty_obligations',
    )
    work_date = models.DateField('datum obaveze')
    cold_spot = models.ForeignKey(
        ColdSpot,
        on_delete=models.PROTECT,
        related_name='temperature_duty_obligations',
    )
    occurrence = models.ForeignKey(
        'TaskOccurrence',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='temperature_duty_obligations',
        help_text='Opciona veza na t1 pojavu za taj dan.',
    )
    evidence_mode = models.CharField(
        'režim dokaza',
        max_length=16,
        choices=EvidenceMode.choices,
        help_text='Zamrznuto pri uključivanju u dnevni snapshot (monitoring_enabled tada).',
    )
    included_at = models.DateTimeField('uključeno u snapshot')

    # Trajni dokaz (B5). Null = još nije prihvaćen / nasleđeni zapis pre B5.
    satisfied_reading = models.ForeignKey(
        'TemperatureReading',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='satisfied_duty_obligations',
        help_text='Prvo prihvaćeno merenje koje zadovoljava obavezu. Ne zamenjuje se.',
    )
    evidence_kind = models.CharField(
        'vrsta dokaza',
        max_length=16,
        choices=EvidenceKind.choices,
        blank=True,
        default='',
    )
    accepted_at = models.DateTimeField('prihvaćeno', null=True, blank=True)
    evidence_measured_at = models.DateTimeField(
        'vreme merenja (snimak)',
        null=True,
        blank=True,
    )
    evidence_recorded_at = models.DateTimeField(
        'vreme evidentiranja (snimak)',
        null=True,
        blank=True,
    )
    evidence_value_c = models.DecimalField(
        'temperatura dokaza °C',
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
    )
    evidence_manual_context = models.CharField(
        'kontekst ručnog dokaza',
        max_length=32,
        blank=True,
        default='',
    )
    evidence_window_start = models.DateTimeField(
        'početak senzorskog prozora',
        null=True,
        blank=True,
    )
    evidence_window_end = models.DateTimeField(
        'kraj senzorskog prozora',
        null=True,
        blank=True,
    )
    evidence_min_c = models.DecimalField(
        'min °C pri prihvatanju',
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
    )
    evidence_max_c = models.DecimalField(
        'max °C pri prihvatanju',
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
    )
    evidence_is_oor = models.BooleanField(
        'van granica pri prihvatanju',
        null=True,
        blank=True,
    )
    evidence_is_late = models.BooleanField(
        'dokaz sa zakašnjenjem',
        null=True,
        blank=True,
        help_text='True ako je merenje ili evidentiranje nakon due_at (isti dan).',
    )

    # Dokumentovano izuzeće (B6). Nije merenje; ne zamenjuje zaključan dokaz.
    exempted_at = models.DateTimeField('izuzeto', null=True, blank=True)
    exempted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='temperature_duty_exemptions',
    )
    exemption_reason = models.CharField(
        'razlog izuzeća',
        max_length=32,
        choices=ExemptionReason.choices,
        blank=True,
        default='',
    )
    exemption_detail = models.TextField('obrazloženje izuzeća', blank=True, default='')

    class Meta:
        ordering = ['work_date', 'cold_spot_id', 'pk']
        verbose_name = 'obaveza dnevne temperature'
        verbose_name_plural = 'obaveze dnevne temperature'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'work_date', 'cold_spot'],
                name='uniq_temp_duty_obligation_day_spot',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(satisfied_reading__isnull=True, evidence_kind='')
                    | models.Q(
                        satisfied_reading__isnull=False,
                        evidence_kind__in=['manual', 'sensor', 'backup_manual'],
                        accepted_at__isnull=False,
                        evidence_value_c__isnull=False,
                        evidence_recorded_at__isnull=False,
                    )
                ),
                name='tempduty_locked_evidence_consistent',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(exempted_at__isnull=True, exemption_reason='', exempted_by__isnull=True)
                    | models.Q(
                        exempted_at__isnull=False,
                        exempted_by__isnull=False,
                        exemption_reason__in=[
                            'temporarily_unused',
                            'removed',
                            'broken_relocated',
                            'other',
                        ],
                    )
                ),
                name='tempduty_exemption_consistent',
            ),
            models.CheckConstraint(
                condition=~(
                    models.Q(satisfied_reading__isnull=False)
                    & models.Q(exempted_at__isnull=False)
                ),
                name='tempduty_not_both_evidence_and_exemption',
            ),
        ]
        indexes = [
            models.Index(
                fields=['organization', 'work_date'],
                name='tempduty_org_date',
            ),
            models.Index(
                fields=['satisfied_reading'],
                name='tempduty_satisfied_reading',
            ),
        ]

    def __str__(self):
        return f't1 · {self.work_date} · {self.cold_spot_id} · {self.evidence_mode}'

    @property
    def has_locked_evidence(self) -> bool:
        return self.satisfied_reading_id is not None

    @property
    def is_exempted(self) -> bool:
        return self.exempted_at is not None and bool(self.exemption_reason)

    def clean(self):
        super().clean()
        errors = {}
        if self.cold_spot_id and self.organization_id:
            if self.cold_spot.organization_id != self.organization_id:
                errors['cold_spot'] = 'Merna pozicija mora pripadati objektu.'
        if self.occurrence_id and self.organization_id:
            if self.occurrence.organization_id != self.organization_id:
                errors['occurrence'] = 'Pojava mora pripadati objektu.'
        if self.satisfied_reading_id and self.organization_id:
            if self.satisfied_reading.organization_id != self.organization_id:
                errors['satisfied_reading'] = 'Dokaz mora pripadati objektu.'
            if self.satisfied_reading.cold_spot_id != self.cold_spot_id:
                errors['satisfied_reading'] = 'Dokaz mora pripadati istoj poziciji.'
        if self.satisfied_reading_id and self.exempted_at is not None:
            errors['exemption_reason'] = 'Izuzeta obaveza ne može imati merenje kao dokaz.'
        if self.exemption_reason == self.ExemptionReason.OTHER and not (self.exemption_detail or '').strip():
            errors['exemption_detail'] = 'Za drugi razlog upiši obrazloženje.'
        if self.exempted_by_id and self.organization_id:
            # tenant check deferred to service (user may be platform admin preview)
            pass
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.get('raw'):
            previous = (
                TemperatureDutyObligation.objects.filter(pk=self.pk)
                .values(
                    'satisfied_reading_id',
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
                    'exempted_by_id',
                    'exemption_reason',
                    'exemption_detail',
                )
                .first()
            )
            if previous is not None:
                if previous['satisfied_reading_id'] is not None:
                    for field, old in previous.items():
                        if field.startswith('exempt'):
                            continue
                        if getattr(self, field) != old:
                            raise ValidationError(
                                'Zaključani dokaz dnevne obaveze se ne menja.'
                            )
                if previous['exempted_at'] is not None:
                    for field in (
                        'exempted_at',
                        'exempted_by_id',
                        'exemption_reason',
                        'exemption_detail',
                    ):
                        if getattr(self, field) != previous[field]:
                            raise ValidationError('Odobreno izuzeće se ne menja.')
            self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.satisfied_reading_id or self.exempted_at:
            raise ValidationError(
                'Obaveza sa zaključanim dokazom ili izuzećem se ne briše.'
            )
        return super().delete(*args, **kwargs)


class TemperatureReadingQuerySet(models.QuerySet):
    """B8B/B8B.1: spreči update/bulk_update/delete zaključanih dokaza (ORM).

    Ne štiti direktan SQL.
    Napomena: Django bulk_update ne poziva update() — zato je override poseban.
    """

    _LOCKED_FIELDS = frozenset({
        'value_c',
        'min_c',
        'max_c',
        'is_within_limits',
        'source',
        'manual_context',
        'recorded_at',
        'measured_at',
        'work_date',
        'cold_spot_id',
        'cold_spot',
        'organization_id',
        'organization',
    })

    def _has_locked(self):
        return self.filter(satisfied_duty_obligations__isnull=False).exists()

    def _locked_ids_among(self, pks):
        if not pks:
            return False
        return TemperatureReading.objects.filter(
            pk__in=pks,
            satisfied_duty_obligations__isnull=False,
        ).exists()

    def update(self, **kwargs):
        if self._LOCKED_FIELDS.intersection(kwargs) and self._has_locked():
            raise ValidationError(
                'Merenje koje je dokaz dnevne temperaturne kontrole ne može se menjati.'
            )
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        field_names = {
            (f if isinstance(f, str) else getattr(f, 'name', f))
            for f in fields
        }
        if self._LOCKED_FIELDS.intersection(field_names):
            pks = [obj.pk for obj in objs if getattr(obj, 'pk', None)]
            if self._locked_ids_among(pks):
                raise ValidationError(
                    'Merenje koje je dokaz dnevne temperaturne kontrole ne može se menjati.'
                )
        return super().bulk_update(objs, fields, batch_size=batch_size)

    def delete(self):
        if self._has_locked():
            raise ValidationError(
                'Merenje koje je dokaz dnevne temperaturne kontrole ne može se brisati.'
            )
        return super().delete()


class TemperatureReading(models.Model):
    class Source(models.TextChoices):
        MANUAL = 'manual', 'Ručno'
        SENSOR = 'sensor', 'Senzor'

    class ManualContext(models.TextChoices):
        """Kontekst rezervnog / redovnog ručnog unosa — ne menja work_date."""

        REGULAR = '', 'Redovna evidencija'
        SENSOR_OUTAGE = 'sensor_outage', 'Kvar / nestanak senzora'
        POWER_OUTAGE = 'power_outage', 'Prekid napajanja'
        COMMUNICATION = 'communication', 'Prekid komunikacije'
        VERIFICATION = 'verification', 'Provera sumnjive vrednosti'
        OTHER = 'other', 'Drugo'

    objects = TemperatureReadingQuerySet.as_manager()

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='temperature_readings',
    )
    cold_spot = models.ForeignKey(
        ColdSpot,
        on_delete=models.PROTECT,
        related_name='readings',
    )
    work_date = models.DateField('datum')
    value_c = models.DecimalField('temperatura °C', max_digits=5, decimal_places=1)
    min_c = models.DecimalField('min °C', max_digits=5, decimal_places=1)
    max_c = models.DecimalField('max °C', max_digits=5, decimal_places=1)
    is_within_limits = models.BooleanField('u granicama')
    source = models.CharField(
        'izvor merenja',
        max_length=16,
        choices=Source.choices,
        default=Source.MANUAL,
        help_text='Ručni unos ostaje regularan način za objekte bez senzora.',
    )
    manual_context = models.CharField(
        'kontekst ručnog unosa',
        max_length=32,
        blank=True,
        choices=ManualContext.choices,
        default='',
        help_text=(
            'Prazno = redovna evidencija. Popunjeno = rezervni unos '
            '(kvar, napajanje, komunikacija, provera). Ne zatvara AlarmEpisode.'
        ),
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='temperature_readings',
    )
    recorded_at = models.DateTimeField(
        'upisano',
        help_text=(
            'Stvarno vreme unosa. work_date i t1 i dalje slede ovaj trenutak.'
        ),
    )
    measured_at = models.DateTimeField(
        'vreme merenja',
        null=True,
        blank=True,
        help_text=(
            'Opciono vreme merenja (npr. backdated). Ako je prazno, alarmni tok '
            'koristi recorded_at. Ne menja work_date ni t1.'
        ),
    )
    corrective_action = models.TextField('korektivna mera', blank=True)
    corrective_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='temperature_correctives',
    )
    corrective_at = models.DateTimeField('korektivna mera upisana', null=True, blank=True)

    class Meta:
        ordering = ['-recorded_at', '-id']
        verbose_name = 'merenje temperature'
        verbose_name_plural = 'merenja temperature'
        indexes = [
            models.Index(
                fields=['organization', 'work_date'],
                name='tempread_org_date',
            ),
        ]

    def __str__(self):
        return f'{self.cold_spot} · {self.value_c} °C'

    @property
    def alert_open(self):
        """True dok odstupanje još nema evidentiranu reakciju.

        Reakcija nije dokaz oporavka — to se vidi tek novim merenjem u granicama
        (vidi open_alerts). Ovo polje ostaje usko: „čeka reakciju“.
        """
        return not self.is_within_limits and not (self.corrective_action or '').strip()

    def clean(self):
        super().clean()
        errors = {}
        if self.cold_spot_id and self.organization_id:
            if self.cold_spot.organization_id != self.organization_id:
                errors['cold_spot'] = 'Merna tačka mora pripadati objektu.'
        if self.value_c is not None and self.min_c is not None and self.max_c is not None:
            within = self.min_c <= self.value_c <= self.max_c
            if self.is_within_limits is None:
                self.is_within_limits = within
            elif self.is_within_limits != within:
                errors['value_c'] = 'Status granica ne odgovara upisanoj temperaturi.'
        if (self.corrective_action or '').strip():
            if self.is_within_limits:
                errors['corrective_action'] = 'Korektivna mera važi samo za merenje van granica.'
            if self.corrective_by_id is None:
                errors['corrective_by'] = 'Korektivna mera mora imati izvršioca.'
            if self.corrective_at is None:
                errors['corrective_at'] = 'Korektivna mera mora imati vreme.'
        if errors:
            raise ValidationError(errors)

    def is_locked_duty_evidence(self) -> bool:
        if not self.pk:
            return False
        return TemperatureDutyObligation.objects.filter(satisfied_reading_id=self.pk).exists()

    def save(self, *args, **kwargs):
        if not kwargs.get('raw'):
            if (
                self.value_c is not None
                and self.min_c is not None
                and self.max_c is not None
                and self.is_within_limits is None
            ):
                self.is_within_limits = self.min_c <= self.value_c <= self.max_c
            if self.pk:
                locked = TemperatureDutyObligation.objects.filter(
                    satisfied_reading_id=self.pk,
                ).exists()
                if locked:
                    previous = (
                        TemperatureReading.objects
                        .filter(pk=self.pk)
                        .values(
                            'value_c',
                            'min_c',
                            'max_c',
                            'is_within_limits',
                            'source',
                            'manual_context',
                            'recorded_at',
                            'measured_at',
                            'work_date',
                            'cold_spot_id',
                            'organization_id',
                        )
                        .first()
                    )
                    if previous is not None:
                        for field, old in previous.items():
                            if getattr(self, field) != old:
                                raise ValidationError(
                                    'Merenje koje je dokaz dnevne temperaturne kontrole '
                                    'ne može se menjati.'
                                )
            self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.is_locked_duty_evidence():
            raise ValidationError(
                'Merenje koje je dokaz dnevne temperaturne kontrole ne može se brisati.'
            )
        return super().delete(*args, **kwargs)


class MeasurementParameter(models.TextChoices):
    """Merni parametar na poziciji (ColdSpot). Uređaj/senzor mapira se spolja."""

    TEMPERATURE = 'temperature', 'Temperatura'
    HUMIDITY = 'humidity', 'Relativna vlažnost'


class AlarmEpisode(models.Model):
    """
    Jedna neprekinuta neusaglašenost (po poziciji + parametru + izvoru).

    Tehničko stanje: recovered_at (null = nije temperaturno oporavljeno).
    Administrativno zatvaranje: administratively_closed_at (odvojeno od oporavka).
    Operativno otvoreno = recovered_at IS NULL AND administratively_closed_at IS NULL.
    Kandidat vs potvrđen alarm: triggered_at (null = ispod tolerancije).
    Potvrda zaposlenog: acknowledged_at (odvojeno).
    Reakcija: reacted_at + AlarmEpisodeReaction istorija (odvojeno).

    source=manual i source=sensor su odvojeni tokovi: ručno ne zatvara senzorsku
    epizodu i obrnuto. Jedna aktivna epizoda po (org, spot, parameter, source).
    """

    ADMIN_CLOSURE_FIELD_NAMES = (
        'administratively_closed_at',
        'administratively_closed_by_id',
        'administrative_closure_reason',
        'administrative_food_disposition',
        'administrative_actions_taken',
    )

    class Type(models.TextChoices):
        TEMP_HIGH = 'temp_high', 'Temperatura iznad granice'
        TEMP_LOW = 'temp_low', 'Temperatura ispod granice'
        HUMIDITY_HIGH = 'humidity_high', 'Vlažnost iznad granice'
        HUMIDITY_LOW = 'humidity_low', 'Vlažnost ispod granice'
        OFFLINE = 'offline', 'Nedostaje očitavanje'
        SENSOR_FAULT = 'sensor_fault', 'Kvar senzora'

    class Source(models.TextChoices):
        SENSOR = 'sensor', 'Automatski senzor'
        MANUAL = 'manual', 'Ručno OB-10'

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='alarm_episodes',
    )
    cold_spot = models.ForeignKey(
        ColdSpot,
        on_delete=models.PROTECT,
        related_name='alarm_episodes',
    )
    parameter = models.CharField(
        'parametar',
        max_length=32,
        choices=MeasurementParameter.choices,
        default=MeasurementParameter.TEMPERATURE,
    )
    source = models.CharField(
        'izvor',
        max_length=16,
        choices=Source.choices,
        default=Source.SENSOR,
        help_text='Ručni i senzorski incidenti teku odvojeno na istoj poziciji.',
    )
    type = models.CharField(max_length=32, choices=Type.choices)
    started_at = models.DateTimeField('početak odstupanja')
    triggered_at = models.DateTimeField(
        'aktiviran alarm',
        null=True,
        blank=True,
        help_text='Kada je ispunjena tolerancija; null = kratkotrajni kandidat.',
    )
    recovered_at = models.DateTimeField('oporavak', null=True, blank=True)
    administratively_closed_at = models.DateTimeField(
        'administrativno zatvaranje',
        null=True,
        blank=True,
        help_text='Zatvaranje bez temperaturne normalizacije (npr. uklonjena oprema).',
    )
    administratively_closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='alarm_episodes_admin_closed',
    )
    administrative_closure_reason = models.TextField(
        'razlog administrativnog zatvaranja',
        blank=True,
    )
    administrative_food_disposition = models.TextField(
        'postupanje sa hranom',
        blank=True,
        help_text='Uključujući obrazloženje ako hrane nije bilo.',
    )
    administrative_actions_taken = models.TextField(
        'preduzete aktivnosti',
        blank=True,
    )
    # Vrednosti su u jedinici parametra (°C ili %RH) — imena *_c zadržana radi kompatibilnosti.
    min_c_seen = models.DecimalField(
        'min svih očitavanja',
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Minimum svih očitavanja tokom epizode (uključujući oporavak).',
    )
    max_c_seen = models.DecimalField(
        'max svih očitavanja',
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Maksimum svih očitavanja tokom epizode (uključujući oporavak).',
    )
    min_violation_c = models.DecimalField(
        'min odstupanja',
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Minimum samo odstupajućih očitavanja.',
    )
    max_violation_c = models.DecimalField(
        'max odstupanja',
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Maksimum samo odstupajućih očitavanja.',
    )
    last_value_c = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    recovery_value_c = models.DecimalField(
        'vrednost pri oporavku',
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Vrednost očitavanja kojim je potvrđen oporavak.',
    )
    last_reading_at = models.DateTimeField(null=True, blank=True)
    violating_reading_count = models.PositiveIntegerField(default=0)
    snapshot_min_c = models.DecimalField(max_digits=5, decimal_places=1)
    snapshot_max_c = models.DecimalField(max_digits=5, decimal_places=1)
    consecutive_good_count = models.PositiveSmallIntegerField(default=0)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='alarm_episodes_acknowledged',
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    reaction_note = models.TextField(blank=True)
    reacted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='alarm_episodes_reacted',
    )
    reacted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-started_at', '-id']
        verbose_name = 'alarmna epizoda'
        verbose_name_plural = 'alarmne epizode'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'cold_spot', 'parameter', 'source'],
                condition=models.Q(
                    recovered_at__isnull=True,
                    administratively_closed_at__isnull=True,
                ),
                name='uniq_open_alarm_episode_source',
            ),
        ]
        indexes = [
            models.Index(
                fields=['organization', 'cold_spot', 'parameter', 'recovered_at'],
                name='alarmeep_org_spot_param',
            ),
            models.Index(
                fields=['organization', 'triggered_at', 'recovered_at'],
                name='alarmeep_org_trigger',
            ),
            models.Index(
                fields=['organization', 'source', 'recovered_at'],
                name='alarmeep_org_source',
            ),
            models.Index(
                fields=['organization', 'administratively_closed_at'],
                name='alarmeep_org_admin_close',
            ),
        ]

    def __str__(self):
        return f'{self.cold_spot} · {self.get_type_display()}'

    @property
    def is_administratively_closed(self):
        return self.administratively_closed_at is not None

    @property
    def is_open(self):
        return self.recovered_at is None and self.administratively_closed_at is None

    @property
    def is_candidate(self):
        return self.is_open and self.triggered_at is None

    @property
    def is_active_alarm(self):
        return self.is_open and self.triggered_at is not None

    @property
    def is_recovered(self):
        return self.recovered_at is not None

    @property
    def is_acknowledged(self):
        return self.acknowledged_at is not None

    @property
    def has_reaction(self):
        return bool((self.reaction_note or '').strip()) or self.reacted_at is not None

    def clean(self):
        super().clean()
        errors = {}
        if self.cold_spot_id and self.organization_id:
            if self.cold_spot.organization_id != self.organization_id:
                errors['cold_spot'] = 'Merna pozicija mora pripadati objektu.'
        if self.parameter == MeasurementParameter.TEMPERATURE:
            if self.type not in (
                self.Type.TEMP_HIGH,
                self.Type.TEMP_LOW,
                self.Type.OFFLINE,
                self.Type.SENSOR_FAULT,
            ):
                errors['type'] = 'Tip alarma ne odgovara parametru temperature.'
        elif self.parameter == MeasurementParameter.HUMIDITY:
            if self.type not in (
                self.Type.HUMIDITY_HIGH,
                self.Type.HUMIDITY_LOW,
                self.Type.OFFLINE,
                self.Type.SENSOR_FAULT,
            ):
                errors['type'] = 'Tip alarma ne odgovara parametru vlažnosti.'
        if self.administratively_closed_at is not None:
            if self.administratively_closed_by_id is None:
                errors['administratively_closed_by'] = 'Ovlašćeno lice je obavezno.'
            if not (self.administrative_closure_reason or '').strip():
                errors['administrative_closure_reason'] = 'Upiši razlog zatvaranja.'
            if not (self.administrative_food_disposition or '').strip():
                errors['administrative_food_disposition'] = (
                    'Upiši postupanje sa hranom (ili obrazloženje ako hrane nije bilo).'
                )
            if not (self.administrative_actions_taken or '').strip():
                errors['administrative_actions_taken'] = 'Upiši preduzete aktivnosti.'
            if self.recovered_at is not None:
                errors['recovered_at'] = (
                    'Administrativno zatvorena epizoda ne sme imati temperaturni oporavak.'
                )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            prev = (
                type(self).objects.filter(pk=self.pk)
                .values(
                    'administratively_closed_at',
                    'administratively_closed_by_id',
                    'administrative_closure_reason',
                    'administrative_food_disposition',
                    'administrative_actions_taken',
                    'recovered_at',
                )
                .first()
            )
            if prev and prev['administratively_closed_at'] is not None:
                if self.administratively_closed_at != prev['administratively_closed_at']:
                    raise ValidationError('Administrativno zatvaranje se ne menja.')
                if self.administratively_closed_by_id != prev['administratively_closed_by_id']:
                    raise ValidationError('Administrativno zatvaranje se ne menja.')
                if (self.administrative_closure_reason or '') != (
                    prev['administrative_closure_reason'] or ''
                ):
                    raise ValidationError('Administrativno zatvaranje se ne menja.')
                if (self.administrative_food_disposition or '') != (
                    prev['administrative_food_disposition'] or ''
                ):
                    raise ValidationError('Administrativno zatvaranje se ne menja.')
                if (self.administrative_actions_taken or '') != (
                    prev['administrative_actions_taken'] or ''
                ):
                    raise ValidationError('Administrativno zatvaranje se ne menja.')
                if self.recovered_at is not None and prev['recovered_at'] is None:
                    raise ValidationError(
                        'Administrativno zatvorena epizoda ne može postati temperaturno oporavljena.'
                    )
        return super().save(*args, **kwargs)


class AlarmEpisodeReaction(models.Model):
    """Vremenski sled reakcija zaposlenog na alarmnu epizodu (ne OB-01)."""

    episode = models.ForeignKey(
        AlarmEpisode,
        on_delete=models.CASCADE,
        related_name='reactions',
    )
    note = models.TextField('reakcija')
    reacted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='alarm_episode_reactions',
    )
    reacted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['reacted_at', 'id']
        verbose_name = 'reakcija na alarm'
        verbose_name_plural = 'reakcije na alarme'

    def __str__(self):
        return f'Reakcija · {self.episode_id} · {self.reacted_at}'


class AlarmObservation(models.Model):
    """
    Idempotentni ledger očitavanja za obradu alarma.

    Vremenska osnova: measured_at (vreme merenja), ne received_at i ne work_date.
    IoT identifikatori su spoljni (centralni Device/Sensor/Measurement) — bez lokalnog dupliranja uređaja.
    """

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='alarm_observations',
    )
    cold_spot = models.ForeignKey(
        ColdSpot,
        on_delete=models.PROTECT,
        related_name='alarm_observations',
    )
    parameter = models.CharField(
        max_length=32,
        choices=MeasurementParameter.choices,
        default=MeasurementParameter.TEMPERATURE,
    )
    source = models.CharField(
        'izvor',
        max_length=16,
        choices=AlarmEpisode.Source.choices,
        default=AlarmEpisode.Source.SENSOR,
    )
    value = models.DecimalField(max_digits=6, decimal_places=2)
    measured_at = models.DateTimeField('vreme merenja')
    received_at = models.DateTimeField('vreme prijema', null=True, blank=True)
    temperature_reading = models.OneToOneField(
        TemperatureReading,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='alarm_observation',
    )
    external_device_id = models.CharField(max_length=64, blank=True)
    external_sensor_id = models.CharField(max_length=64, blank=True)
    external_measurement_id = models.CharField(max_length=64, blank=True)
    episode = models.ForeignKey(
        AlarmEpisode,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='observations',
    )
    applied = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['measured_at', 'id']
        verbose_name = 'očitavanje za alarm'
        verbose_name_plural = 'očitavanja za alarme'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'external_measurement_id'],
                condition=~models.Q(external_measurement_id=''),
                name='uniq_alarm_obs_external_measurement',
            ),
        ]
        indexes = [
            models.Index(
                fields=['organization', 'cold_spot', 'parameter', 'measured_at'],
                name='alarmobs_stream_time',
            ),
            models.Index(
                fields=['organization', 'cold_spot', 'parameter', 'source', 'measured_at'],
                name='alarmobs_stream_source',
            ),
        ]

    def __str__(self):
        return f'{self.cold_spot} · {self.parameter} · {self.value}'

    def clean(self):
        super().clean()
        if self.cold_spot_id and self.organization_id:
            if self.cold_spot.organization_id != self.organization_id:
                raise ValidationError({'cold_spot': 'Merna pozicija mora pripadati objektu.'})
        if self.temperature_reading_id and self.temperature_reading_id:
            reading = self.temperature_reading
            if reading.organization_id != self.organization_id:
                raise ValidationError({'temperature_reading': 'Merenje ne pripada objektu.'})


class CorrectiveActionQuerySet(models.QuerySet):
    """B8B: QuerySet.delete ne sme zaobići Model.delete zaštitu."""

    def delete(self):
        raise ValidationError(
            'Korektivna mera se ne briše; zatvoreni zapisi ostaju sačuvani.'
        )

    def unsafe_hard_delete(self):
        """Samo test/dev cleanup (uz HASAP wipe ili izolovani TestCase setUp)."""
        return super().delete()

    def update(self, **kwargs):
        # Dozvoli statusne izmene kroz servis; zabrani masovno brisanje preko update tricks.
        return super().update(**kwargs)


class CorrectiveAction(models.Model):
    """Formalni nalog za korektivne mere (OB-01).

    Etapa 1: model + DB ograničenja. Statusne tranzicije, numeracija i
    idempotentno otvaranje iz incidenta pripadaju budućem servisnom sloju.

    Tehnički oporavak temperature / recovered_at nije dokaz bezbednosti hrane
    i ne zatvara ovaj zapis.
    """

    objects = CorrectiveActionQuerySet.as_manager()

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Nacrt'
        OPEN = 'open', 'Otvoreno'
        EXECUTED = 'executed', 'Sprovedeno'
        CLOSED = 'closed', 'Zatvoreno'

    class SourceType(models.TextChoices):
        ALARM_EPISODE = 'alarm_episode', 'Alarm'
        TEMPERATURE_READING = 'temperature_reading', 'OB-10'
        HYGIENE_CHECK = 'hygiene_check', 'OB-11'
        GOODS_RECEIPT = 'goods_receipt', 'OB-15'
        MANUAL = 'manual', 'Ručni unos'

    class VerificationResult(models.TextChoices):
        PASSED = 'passed', 'Uspešna'
        FAILED = 'failed', 'Neuspešna'

    ACTIVE_STATUSES = (Status.DRAFT, Status.OPEN, Status.EXECUTED)

    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='corrective_actions',
        verbose_name='objekat',
    )
    number = models.CharField(
        'broj naloga',
        max_length=32,
        blank=True,
        help_text='Godišnji broj, npr. 2026-001. Prazan dok je nacrt bez izdatog broja.',
    )
    number_year = models.PositiveIntegerField(
        'godina naloga',
        null=True,
        blank=True,
        help_text='Kalendarska godina broja; popunjava se zajedno sa number.',
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    detected_at = models.DateTimeField('uočavanje')
    source_type = models.CharField(
        'izvor problema',
        max_length=32,
        choices=SourceType.choices,
    )
    alarm_episode = models.ForeignKey(
        AlarmEpisode,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='corrective_actions',
    )
    temperature_reading = models.ForeignKey(
        TemperatureReading,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='corrective_actions',
    )
    hygiene_check = models.ForeignKey(
        HygieneCheck,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='corrective_actions',
    )
    goods_receipt = models.ForeignKey(
        GoodsReceipt,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='corrective_actions',
    )
    nonconformity_description = models.TextField('opis neusaglašenosti')
    food_impact_assessment = models.TextField(
        'procena uticaja na bezbednost hrane',
        blank=True,
    )
    immediate_actions = models.TextField('odmah preduzete radnje', blank=True)
    planned_action = models.TextField('planirana korektivna mera', blank=True)
    responsible_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='corrective_actions_responsible',
        verbose_name='odgovorno lice',
    )
    due_at = models.DateTimeField('rok', null=True, blank=True)
    execution_note = models.TextField('opis izvršenja', blank=True)
    executed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='corrective_actions_executed',
        verbose_name='izvršilac',
    )
    executed_at = models.DateTimeField('vreme izvršenja', null=True, blank=True)
    verification_result = models.CharField(
        'rezultat verifikacije',
        max_length=16,
        choices=VerificationResult.choices,
        blank=True,
    )
    verification_note = models.TextField('napomena verifikacije', blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='corrective_actions_verified',
        verbose_name='verifikator',
    )
    verified_at = models.DateTimeField('datum verifikacije', null=True, blank=True)
    closed_at = models.DateTimeField('datum zatvaranja', null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='corrective_actions_created',
        verbose_name='autor',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-detected_at', '-id']
        verbose_name = 'korektivna mera (OB-01)'
        verbose_name_plural = 'korektivne mere (OB-01)'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'number'],
                condition=~models.Q(number=''),
                name='uniq_ob01_number_per_org',
            ),
            models.UniqueConstraint(
                fields=['organization', 'alarm_episode'],
                condition=(
                    models.Q(alarm_episode__isnull=False)
                    & models.Q(status__in=['draft', 'open', 'executed'])
                ),
                name='uniq_active_ob01_alarm_episode',
            ),
            models.UniqueConstraint(
                fields=['organization', 'temperature_reading'],
                condition=(
                    models.Q(temperature_reading__isnull=False)
                    & models.Q(status__in=['draft', 'open', 'executed'])
                ),
                name='uniq_active_ob01_temperature_reading',
            ),
            models.UniqueConstraint(
                fields=['organization', 'hygiene_check'],
                condition=(
                    models.Q(hygiene_check__isnull=False)
                    & models.Q(status__in=['draft', 'open', 'executed'])
                ),
                name='uniq_active_ob01_hygiene_check',
            ),
            models.UniqueConstraint(
                fields=['organization', 'goods_receipt'],
                condition=(
                    models.Q(goods_receipt__isnull=False)
                    & models.Q(status__in=['draft', 'open', 'executed'])
                ),
                name='uniq_active_ob01_goods_receipt',
            ),
            models.CheckConstraint(
                name='ob01_source_matches_fks',
                condition=(
                    (
                        models.Q(source_type='manual')
                        & models.Q(alarm_episode__isnull=True)
                        & models.Q(temperature_reading__isnull=True)
                        & models.Q(hygiene_check__isnull=True)
                        & models.Q(goods_receipt__isnull=True)
                    )
                    | (
                        models.Q(source_type='alarm_episode')
                        & models.Q(alarm_episode__isnull=False)
                        & models.Q(temperature_reading__isnull=True)
                        & models.Q(hygiene_check__isnull=True)
                        & models.Q(goods_receipt__isnull=True)
                    )
                    | (
                        models.Q(source_type='temperature_reading')
                        & models.Q(temperature_reading__isnull=False)
                        & models.Q(alarm_episode__isnull=True)
                        & models.Q(hygiene_check__isnull=True)
                        & models.Q(goods_receipt__isnull=True)
                    )
                    | (
                        models.Q(source_type='hygiene_check')
                        & models.Q(hygiene_check__isnull=False)
                        & models.Q(alarm_episode__isnull=True)
                        & models.Q(temperature_reading__isnull=True)
                        & models.Q(goods_receipt__isnull=True)
                    )
                    | (
                        models.Q(source_type='goods_receipt')
                        & models.Q(goods_receipt__isnull=False)
                        & models.Q(alarm_episode__isnull=True)
                        & models.Q(temperature_reading__isnull=True)
                        & models.Q(hygiene_check__isnull=True)
                    )
                ),
            ),
            models.CheckConstraint(
                name='ob01_no_self_verification',
                condition=(
                    models.Q(verified_by__isnull=True)
                    | models.Q(executed_by__isnull=True)
                    | ~models.Q(executed_by=models.F('verified_by'))
                ),
            ),
            models.CheckConstraint(
                name='ob01_closed_requires_passed_verification',
                condition=(
                    ~models.Q(status='closed')
                    | (
                        models.Q(verification_result='passed')
                        & models.Q(verified_by__isnull=False)
                        & models.Q(verified_at__isnull=False)
                        & models.Q(closed_at__isnull=False)
                    )
                ),
            ),
            models.CheckConstraint(
                name='ob01_number_year_with_number',
                condition=(
                    (models.Q(number='') & models.Q(number_year__isnull=True))
                    | (~models.Q(number='') & models.Q(number_year__isnull=False))
                ),
            ),
        ]
        indexes = [
            models.Index(
                fields=['organization', 'status', 'detected_at'],
                name='ob01_org_status_detected',
            ),
            models.Index(
                fields=['organization', 'number_year'],
                name='ob01_org_number_year',
            ),
        ]

    def __str__(self):
        label = self.number or f'nacrt-{self.pk or "?"}'
        return f'OB-01 {label} · {self.get_status_display()}'

    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES

    @property
    def primary_source(self):
        if self.source_type == self.SourceType.ALARM_EPISODE:
            return self.alarm_episode
        if self.source_type == self.SourceType.TEMPERATURE_READING:
            return self.temperature_reading
        if self.source_type == self.SourceType.HYGIENE_CHECK:
            return self.hygiene_check
        if self.source_type == self.SourceType.GOODS_RECEIPT:
            return self.goods_receipt
        return None

    def clean(self):
        super().clean()
        errors = {}
        if self.source_type == self.SourceType.ALARM_EPISODE and self.alarm_episode_id:
            if self.alarm_episode.organization_id != self.organization_id:
                errors['alarm_episode'] = 'Alarmna epizoda mora pripadati objektu.'
        if self.source_type == self.SourceType.TEMPERATURE_READING and self.temperature_reading_id:
            if self.temperature_reading.organization_id != self.organization_id:
                errors['temperature_reading'] = 'Merenje mora pripadati objektu.'
        if self.source_type == self.SourceType.HYGIENE_CHECK and self.hygiene_check_id:
            if self.hygiene_check.organization_id != self.organization_id:
                errors['hygiene_check'] = 'Higijenska kontrola mora pripadati objektu.'
        if self.source_type == self.SourceType.GOODS_RECEIPT and self.goods_receipt_id:
            if self.goods_receipt.organization_id != self.organization_id:
                errors['goods_receipt'] = 'Prijem mora pripadati objektu.'
        if self.responsible_user_id and self.organization_id:
            from organizations.access import user_belongs_to_location
            if not user_belongs_to_location(self.responsible_user, self.organization):
                errors['responsible_user'] = 'Odgovorno lice mora pripadati objektu.'
        if self.executed_by_id and self.verified_by_id and self.executed_by_id == self.verified_by_id:
            errors['verified_by'] = 'Izvršilac ne može verifikovati sopstvenu meru.'
        if self.verification_result == self.VerificationResult.FAILED and self.status == self.Status.CLOSED:
            errors['status'] = 'Neuspešna verifikacija ne zatvara nalog.'
        if self.status == self.Status.CLOSED:
            if self.verification_result != self.VerificationResult.PASSED:
                errors['verification_result'] = 'Zatvaranje zahteva uspešnu verifikaciju.'
            if self.verified_by_id is None:
                errors['verified_by'] = 'Zatvoren nalog mora imati verifikatora.'
            if self.verified_at is None:
                errors['verified_at'] = 'Zatvoren nalog mora imati vreme verifikacije.'
            if self.closed_at is None:
                errors['closed_at'] = 'Zatvoren nalog mora imati datum zatvaranja.'
        if (self.number or '').strip() and self.number_year is None:
            errors['number_year'] = 'Broj naloga zahteva godinu.'
        if self.number_year is not None and not (self.number or '').strip():
            errors['number'] = 'Godina naloga zahteva broj.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not kwargs.get('raw'):
            self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Korektivna mera se ne briše; zatvoreni zapisi ostaju sačuvani.')


class CorrectiveActionEvent(models.Model):
    """Append-only istorija događaja na OB-01 nalogu."""

    class EventType(models.TextChoices):
        CREATED = 'created', 'Kreiran'
        OPENED = 'opened', 'Otvoren'
        UPDATED = 'updated', 'Ažuriran'
        EXECUTED = 'executed', 'Sproveden'
        VERIFIED_PASSED = 'verified_passed', 'Verifikacija uspešna'
        VERIFIED_FAILED = 'verified_failed', 'Verifikacija neuspešna'
        CLOSED = 'closed', 'Zatvoren'
        NOTE = 'note', 'Napomena'

    corrective_action = models.ForeignKey(
        CorrectiveAction,
        on_delete=models.CASCADE,
        related_name='events',
    )
    event_type = models.CharField(max_length=32, choices=EventType.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='corrective_action_events',
    )
    at = models.DateTimeField(auto_now_add=True)
    payload = models.JSONField('podaci o promeni', blank=True, default=dict)

    class Meta:
        ordering = ['at', 'id']
        verbose_name = 'događaj korektivne mere'
        verbose_name_plural = 'događaji korektivnih mera'

    def __str__(self):
        return f'{self.get_event_type_display()} · OB-01 #{self.corrective_action_id}'

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.get('raw'):
            raise ValidationError('Istorija događaja OB-01 se ne menja.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Istorija događaja OB-01 se ne briše.')


class TaskSchedulerLock(models.Model):
    """Singleton red za sprečavanje preklapanja sync_haccp_tasks izvršavanja."""

    singleton = models.PositiveSmallIntegerField(default=1, unique=True)
    holder = models.CharField(max_length=128, blank=True, default='')
    locked_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'zaključavanje schedulera zadataka'
        verbose_name_plural = 'zaključavanja schedulera zadataka'

    def __str__(self):
        return f'scheduler-lock · {self.holder or "slobodno"}'


class TaskSchedulerRun(models.Model):
    """Jedno izvršavanje sync_haccp_tasks (monitoring, bez osetljivih podataka)."""

    class Status(models.TextChoices):
        RUNNING = 'running', 'U toku'
        OK = 'ok', 'Uspešno'
        PARTIAL = 'partial', 'Delimično'
        FAILED = 'failed', 'Neuspešno'
        SKIPPED_LOCKED = 'skipped_locked', 'Preskočeno (zaključano)'

    started_at = models.DateTimeField('početak')
    finished_at = models.DateTimeField('kraj', null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.RUNNING,
    )
    as_of_date = models.DateField('obrađeni lokalni dan')
    organizations_total = models.PositiveIntegerField(default=0)
    organizations_ok = models.PositiveIntegerField(default=0)
    organizations_failed = models.PositiveIntegerField(default=0)
    occurrences_created = models.PositiveIntegerField(default=0)
    obligations_created = models.PositiveIntegerField(default=0)
    incomplete_snapshot_days = models.PositiveIntegerField(
        default=0,
        help_text='Broj prošlih t1 dana sa MISSED bez TemperatureDutyObligation snimka.',
    )
    error_summary = models.TextField(blank=True, default='')
    holder = models.CharField(max_length=128, blank=True, default='')

    class Meta:
        ordering = ['-started_at', '-pk']
        verbose_name = 'izvršavanje schedulera zadataka'
        verbose_name_plural = 'izvršavanja schedulera zadataka'
        indexes = [
            models.Index(fields=['-started_at'], name='tasksched_run_started'),
            models.Index(fields=['status', '-started_at'], name='tasksched_run_status'),
        ]

    def __str__(self):
        return f'{self.started_at} · {self.status} · org {self.organizations_ok}/{self.organizations_total}'


class OrganizationTaskSyncState(models.Model):
    """Per-tenant watermark za incremental catch-up schedulera."""

    organization = models.OneToOneField(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='task_sync_state',
    )
    last_success_date = models.DateField(
        'poslednji uspešno obrađen dan',
        null=True,
        blank=True,
        help_text='Europe/Belgrade datum do kog je sync uspešno stigao (uključujući taj dan).',
    )
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default='')
    last_error_at = models.DateTimeField(null=True, blank=True)
    incomplete_snapshot_dates = models.JSONField(
        default=list,
        blank=True,
        help_text='Lista ISO datuma: t1 MISSED bez dnevnog snapshot-a (ne rekonstruisati).',
    )

    class Meta:
        verbose_name = 'stanje sync-a zadataka objekta'
        verbose_name_plural = 'stanja sync-a zadataka objekata'

    def __str__(self):
        return f'{self.organization_id} · do {self.last_success_date}'


def task_clock_date():
    return timezone.localtime(timezone.now()).date()


def _sync_task_activation(org_task, previous_enabled):
    today = task_clock_date()
    if previous_enabled is None:
        if org_task.enabled:
            _open_task_activation(org_task, org_task.active_from)
        return
    if previous_enabled and not org_task.enabled:
        _close_task_activation(org_task, today)
    elif not previous_enabled and org_task.enabled:
        _open_task_activation(org_task, today)


def _open_task_activation(org_task, started_on):
    if org_task.activations.filter(ended_on__isnull=True).exists():
        return
    OrganizationTaskActivation.objects.create(
        organization_task=org_task,
        started_on=started_on,
    )


def _close_task_activation(org_task, on_date):
    window = org_task.activations.filter(ended_on__isnull=True).order_by('started_on').first()
    if window is None:
        return
    window.ended_on = on_date
    window.save(update_fields=['ended_on'])
