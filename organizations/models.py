from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone
from django.utils.text import slugify


def unique_slug(model, name, *, fallback, max_length=50):
    base = (slugify(name) or fallback)[:max_length]
    slug = base
    number = 2
    while model.objects.filter(slug=slug).exists():
        suffix = f'-{number}'
        slug = f'{base[:max_length - len(suffix)]}{suffix}'
        number += 1
    return slug


def unique_organization_slug(name):
    return unique_slug(Organization, name, fallback='objekat')


class Company(models.Model):
    """Firma. Jedna firma ima jednu ili više lokacija (Organization)."""

    name = models.CharField('naziv', max_length=200)
    slug = models.SlugField(max_length=60, unique=True, blank=True)
    address = models.CharField('adresa sedišta', max_length=300, blank=True, default='')
    zip_code = models.CharField('poštanski broj', max_length=20, blank=True, default='')
    city = models.CharField('grad', max_length=120, blank=True, default='')
    pib = models.CharField('PIB', max_length=20, blank=True, default='')
    mb = models.CharField('matični broj', max_length=20, blank=True, default='')
    created_at = models.DateTimeField('kreirano', auto_now_add=True)
    # B8B: firma je „arhivirana“ kada su sve lokacije arhivirane (ili eksplicitno).
    archived_at = models.DateTimeField('arhivirano', null=True, blank=True)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='companies_archived',
        verbose_name='arhivirao',
    )
    archive_reason = models.TextField('razlog arhiviranja', blank=True, default='')

    class Meta:
        ordering = ['name']
        verbose_name = 'firma'
        verbose_name_plural = 'firme'

    def __str__(self):
        return self.name

    @property
    def is_archived(self) -> bool:
        return self.archived_at is not None

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(Company, self.name, fallback='firma')
        super().save(*args, **kwargs)


class Industry(models.Model):
    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField('naziv', max_length=120)
    description = models.TextField('opis', blank=True)
    sort_order = models.PositiveSmallIntegerField('redosled', default=0)

    class Meta:
        ordering = ['sort_order', 'name']
        verbose_name = 'delatnost'
        verbose_name_plural = 'delatnosti'

    def __str__(self):
        return self.name


class Organization(models.Model):
    """Lokacija (objekat) unutar firme. Operativni podaci i dalje vise na njoj."""

    company = models.ForeignKey(
        Company,
        verbose_name='firma',
        on_delete=models.PROTECT,
        related_name='locations',
    )
    name = models.CharField('naziv', max_length=200)
    address = models.CharField('adresa', max_length=300, blank=True, default='')
    responsible_person = models.CharField(
        'odgovorno lice',
        max_length=200,
        blank=True,
        default='',
    )
    haccp_team = models.TextField(
        'HACCP tim',
        blank=True,
        default='',
        help_text='Članovi tima (jedan po liniji ili slobodan tekst).',
    )
    slug = models.SlugField(max_length=60, unique=True, blank=True)
    industry = models.ForeignKey(
        Industry,
        verbose_name='delatnost',
        on_delete=models.PROTECT,
        related_name='organizations',
    )
    created_at = models.DateTimeField('kreirano', auto_now_add=True)
    tasks_started_on = models.DateField(
        'zadaci važe od',
        help_text='Dan od kog objekat koristi zadatke. Raniji periodi se ne prave.',
    )
    archived_at = models.DateTimeField('arhivirano', null=True, blank=True)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='organizations_archived',
        verbose_name='arhivirao',
    )
    archive_reason = models.TextField('razlog arhiviranja', blank=True, default='')

    class Meta:
        ordering = ['name']
        verbose_name = 'lokacija'
        verbose_name_plural = 'lokacije'
        indexes = [
            models.Index(fields=['archived_at'], name='org_archived_at'),
            models.Index(fields=['company', 'archived_at'], name='org_company_archived'),
        ]

    def __str__(self):
        return self.name

    @property
    def is_archived(self) -> bool:
        return self.archived_at is not None

    def clean(self):
        super().clean()
        if not self.company_id or not self.name:
            return
        clash = Organization.objects.filter(company_id=self.company_id, name__iexact=self.name)
        if self.pk:
            clash = clash.exclude(pk=self.pk)
        if clash.exists():
            raise ValidationError({'name': 'Firma već ima lokaciju sa tim nazivom.'})

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_organization_slug(self.name)
        if self.tasks_started_on is None:
            self.tasks_started_on = timezone.localdate()
        if self.company_id:
            super().save(*args, **kwargs)
            return
        with transaction.atomic():
            self.company = Company.objects.create(name=self.name)
            super().save(*args, **kwargs)


class OrganizationLifecycleEvent(models.Model):
    """Append-only istorija arhiviranja / reaktivacije lokacije (B8B)."""

    class EventType(models.TextChoices):
        ARCHIVED = 'archived', 'Arhivirano'
        REACTIVATED = 'reactivated', 'Ponovo aktivirano'
        COMPANY_ARCHIVED = 'company_archived', 'Firma arhivirana'
        COMPANY_REACTIVATED = 'company_reactivated', 'Firma ponovo aktivirana'

    organization = models.ForeignKey(
        Organization,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='lifecycle_events',
    )
    company = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='lifecycle_events',
    )
    event_type = models.CharField(max_length=32, choices=EventType.choices)
    at = models.DateTimeField('vreme')
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='organization_lifecycle_events',
    )
    reason = models.TextField('razlog', blank=True, default='')
    payload = models.JSONField(blank=True, default=dict)

    class Meta:
        ordering = ['at', 'pk']
        verbose_name = 'lifecycle događaj lokacije'
        verbose_name_plural = 'lifecycle događaji lokacija'
        indexes = [
            models.Index(fields=['organization', 'at'], name='org_life_org_at'),
            models.Index(fields=['company', 'at'], name='org_life_co_at'),
        ]

    def __str__(self):
        target = self.organization_id or self.company_id
        return f'{self.event_type} · {target} · {self.at}'

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.get('raw'):
            raise ValidationError('Lifecycle događaj se ne menja.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Lifecycle događaj se ne briše.')


class Room(models.Model):
    """Prostorija unutar lokacije (npr. Kuhinja, Bar). Merne pozicije se vezuju za nju."""

    organization = models.ForeignKey(
        Organization,
        verbose_name='lokacija',
        on_delete=models.CASCADE,
        related_name='rooms',
    )
    name = models.CharField('naziv', max_length=80)
    sort_order = models.PositiveSmallIntegerField('redosled', default=0)

    class Meta:
        ordering = ['sort_order', 'name', 'pk']
        verbose_name = 'prostorija'
        verbose_name_plural = 'prostorije'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'name'],
                name='uniq_room_name_per_location',
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        name = ' '.join((self.name or '').split())
        self.name = name
        if not name:
            raise ValidationError({'name': 'Upiši naziv prostorije.'})
        clash = Room.objects.filter(organization_id=self.organization_id, name__iexact=name)
        if self.pk:
            clash = clash.exclude(pk=self.pk)
        if clash.exists():
            raise ValidationError({'name': 'Lokacija već ima prostoriju sa tim nazivom.'})


class OrganizationSettings(models.Model):
    organization = models.OneToOneField(
        Organization,
        verbose_name='objekat',
        on_delete=models.CASCADE,
        related_name='settings',
    )
    alarms_enabled = models.BooleanField('alarmi uključeni', default=True)
    temp_min_c = models.DecimalField(
        'donja granica (°C)',
        max_digits=4,
        decimal_places=1,
        default=Decimal('2.0'),
        validators=[MinValueValidator(Decimal('-40')), MaxValueValidator(Decimal('40'))],
    )
    temp_max_c = models.DecimalField(
        'gornja granica (°C)',
        max_digits=4,
        decimal_places=1,
        default=Decimal('8.0'),
        validators=[MinValueValidator(Decimal('-40')), MaxValueValidator(Decimal('40'))],
    )
    sensor_stale_minutes = models.PositiveSmallIntegerField(
        'kasnjenje senzora (min)',
        default=10,
        validators=[MinValueValidator(1), MaxValueValidator(180)],
    )
    updated_at = models.DateTimeField('izmenjeno', auto_now=True)

    class Meta:
        verbose_name = 'podešavanja objekta'
        verbose_name_plural = 'podešavanja objekata'

    def __str__(self):
        return f'Podešavanja · {self.organization}'


class PlatformSupportEvent(models.Model):
    """Append-only trag ulaska/izlaska platform admina u rad na lokaciji."""

    class EventType(models.TextChoices):
        ENTER_WORK = 'enter_work', 'Ulazak u rad'
        LEAVE_WORK = 'leave_work', 'Izlazak iz rada'

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='platform_support_events',
        verbose_name='administrator',
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name='platform_support_events',
        verbose_name='lokacija',
    )
    company = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='platform_support_events',
        verbose_name='firma',
    )
    event_type = models.CharField(max_length=32, choices=EventType.choices)
    at = models.DateTimeField('vreme')

    class Meta:
        ordering = ['-at']
        verbose_name = 'događaj podrške platforme'
        verbose_name_plural = 'događaji podrške platforme'

    def __str__(self):
        return f'{self.event_type} · {self.organization_id} · {self.at}'

    def save(self, *args, **kwargs):
        if self.pk and not kwargs.get('raw'):
            raise ValidationError('Događaj podrške se ne menja.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Događaj podrške se ne briše.')


class Membership(models.Model):
    """Pristup firmi.

    location prazno: korisnik vidi sve lokacije firme.
    location postavljeno: korisnik vidi samo taj objekat.
    Uloga na članstvu odlučuje da li sme da podešava ili samo da radi.
    Kasnija dodela „samo jedan objekat“ je izmena ovog reda, ne novi model.
    """

    class Role(models.TextChoices):
        OWNER = 'owner', 'Vlasnik'
        MANAGER = 'manager', 'Menadžer'
        STAFF = 'staff', 'Zaposleni'

    user = models.ForeignKey(
        'accounts.User',
        verbose_name='korisnik',
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    company = models.ForeignKey(
        Company,
        verbose_name='firma',
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    location = models.ForeignKey(
        Organization,
        verbose_name='lokacija',
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='scoped_memberships',
        help_text='Prazno znači sve lokacije firme.',
    )
    role = models.CharField('uloga', max_length=32, choices=Role.choices)

    class Meta:
        verbose_name = 'članstvo'
        verbose_name_plural = 'članstva'
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'company'],
                condition=models.Q(location__isnull=True),
                name='uniq_membership_company_wide',
            ),
            models.UniqueConstraint(
                fields=['user', 'location'],
                condition=models.Q(location__isnull=False),
                name='uniq_membership_location',
            ),
        ]

    def __str__(self):
        scope = self.location.name if self.location_id else 'sve lokacije'
        return f'{self.user} · {self.company} · {scope}'

    def clean(self):
        super().clean()
        if self.location_id and self.company_id and self.location.company_id != self.company_id:
            raise ValidationError({'location': 'Lokacija ne pripada ovoj firmi.'})
