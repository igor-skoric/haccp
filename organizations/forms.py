from decimal import Decimal

from django import forms
from django.core.validators import MaxValueValidator, MinValueValidator

from ops.models import ColdSpot, OrganizationTask, TaskDefinition

from .models import Industry, Membership, Organization, OrganizationSettings, Room


def _org_default_temp_limits(organization):
    """Podrazumevane granice objekta (2–8 °C ako nema podešavanja)."""
    min_c = Decimal('2.0')
    max_c = Decimal('8.0')
    if organization is None:
        return min_c, max_c
    try:
        cfg = organization.settings
        return cfg.temp_min_c, cfg.temp_max_c
    except OrganizationSettings.DoesNotExist:
        return min_c, max_c

WEEKDAYS = (
    (0, 'Ponedeljak'),
    (1, 'Utorak'),
    (2, 'Sreda'),
    (3, 'Četvrtak'),
    (4, 'Petak'),
    (5, 'Subota'),
    (6, 'Nedelja'),
)


class CompanyNameForm(forms.Form):
    """Detalji firme za DMS merge (naziv, sedište, grad, PIB, MB)."""

    name = forms.CharField(label='Naziv firme', max_length=200)
    address = forms.CharField(
        label='Adresa sedišta',
        max_length=300,
        required=False,
    )
    zip_code = forms.CharField(label='Poštanski broj', max_length=20, required=False)
    city = forms.CharField(label='Grad', max_length=120, required=False)
    pib = forms.CharField(label='PIB', max_length=20, required=False)
    mb = forms.CharField(label='Matični broj', max_length=20, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'input'

    def clean_name(self):
        return ' '.join(self.cleaned_data['name'].split())

    def clean_address(self):
        return ' '.join((self.cleaned_data.get('address') or '').split())

    def clean_zip_code(self):
        return ''.join((self.cleaned_data.get('zip_code') or '').split())

    def clean_city(self):
        return ' '.join((self.cleaned_data.get('city') or '').split())

    def clean_pib(self):
        return ''.join((self.cleaned_data.get('pib') or '').split())

    def clean_mb(self):
        return ''.join((self.cleaned_data.get('mb') or '').split())


# Alias — isti oblik; stariji kod / testovi mogu koristiti bilo koje ime.
CompanyDetailsForm = CompanyNameForm


class PlatformCreateClientForm(forms.Form):
    """Novi klijent: firma + prva lokacija + vlasnik."""

    company_name = forms.CharField(label='Naziv firme', max_length=200)
    location_name = forms.CharField(label='Naziv lokacije', max_length=200)
    address = forms.CharField(
        label='Adresa',
        max_length=300,
        error_messages={'required': 'Upiši adresu lokacije.'},
    )
    industry = forms.ModelChoiceField(
        label='Delatnost',
        queryset=Industry.objects.none(),
        empty_label='Izaberite delatnost',
    )
    owner_first_name = forms.CharField(label='Ime vlasnika', max_length=150, required=False)
    owner_last_name = forms.CharField(label='Prezime vlasnika', max_length=150, required=False)
    owner_username = forms.CharField(label='Korisničko ime vlasnika', max_length=150)
    owner_email = forms.EmailField(label='E-pošta vlasnika', required=False)
    owner_phone = forms.CharField(label='Telefon vlasnika', max_length=40, required=False)
    owner_password1 = forms.CharField(label='Lozinka vlasnika', widget=forms.PasswordInput)
    owner_password2 = forms.CharField(label='Ponovi lozinku', widget=forms.PasswordInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['industry'].queryset = Industry.objects.order_by('sort_order', 'name')
        for name, field in self.fields.items():
            field.widget.attrs['class'] = 'input'
        self.fields['owner_username'].widget.attrs.update({
            'autocapitalize': 'none',
            'spellcheck': 'false',
            'autocomplete': 'off',
        })
        self.fields['owner_password1'].widget.attrs['autocomplete'] = 'new-password'
        self.fields['owner_password2'].widget.attrs['autocomplete'] = 'new-password'

    def clean_company_name(self):
        return ' '.join(self.cleaned_data['company_name'].split())

    def clean_location_name(self):
        return ' '.join(self.cleaned_data['location_name'].split())

    def clean_address(self):
        address = ' '.join(self.cleaned_data['address'].split())
        if not address:
            raise forms.ValidationError('Upiši adresu lokacije.')
        return address

    def clean_owner_first_name(self):
        return ' '.join((self.cleaned_data.get('owner_first_name') or '').split())

    def clean_owner_last_name(self):
        return ' '.join((self.cleaned_data.get('owner_last_name') or '').split())

    def clean_owner_phone(self):
        return ' '.join((self.cleaned_data.get('owner_phone') or '').split())

    def clean_owner_username(self):
        from accounts.models import User
        username = self.cleaned_data['owner_username'].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('Korisničko ime je zauzeto.')
        return username

    def clean(self):
        cleaned = super().clean()
        pwd1 = cleaned.get('owner_password1')
        pwd2 = cleaned.get('owner_password2')
        if pwd1 and pwd2 and pwd1 != pwd2:
            self.add_error('owner_password2', 'Lozinke se ne poklapaju.')
        return cleaned


class LocationForm(forms.Form):
    name = forms.CharField(label='Naziv', max_length=200)
    address = forms.CharField(
        label='Adresa',
        max_length=300,
        error_messages={'required': 'Upiši adresu lokacije.'},
    )
    industry = forms.ModelChoiceField(
        label='Delatnost',
        queryset=Industry.objects.none(),
        empty_label='Izaberite delatnost',
    )
    responsible_person = forms.CharField(
        label='Odgovorno lice',
        max_length=200,
        required=False,
    )
    haccp_team = forms.CharField(
        label='HACCP tim',
        required=False,
        widget=forms.Textarea(attrs={'rows': 3}),
        help_text='Jedan član po liniji ili slobodan tekst.',
    )

    def __init__(self, *args, company=None, location=None, **kwargs):
        self.company = company
        self.location = location
        super().__init__(*args, **kwargs)
        self.fields['industry'].queryset = Industry.objects.order_by('sort_order', 'name')
        for field in self.fields.values():
            field.widget.attrs['class'] = 'input'

    def clean_name(self):
        name = ' '.join(self.cleaned_data['name'].split())
        clash = Organization.objects.filter(company=self.company, name__iexact=name)
        if self.location is not None:
            clash = clash.exclude(pk=self.location.pk)
        if self.company is not None and clash.exists():
            raise forms.ValidationError('Firma već ima lokaciju sa tim nazivom.')
        return name

    def clean_address(self):
        address = ' '.join(self.cleaned_data['address'].split())
        if not address:
            raise forms.ValidationError('Upiši adresu lokacije.')
        return address

    def clean_responsible_person(self):
        return ' '.join((self.cleaned_data.get('responsible_person') or '').split())

    def clean_haccp_team(self):
        return (self.cleaned_data.get('haccp_team') or '').strip()


class _SettingsForm(forms.ModelForm):
    class Meta:
        model = OrganizationSettings
        fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name == 'alarms_enabled':
                continue
            field.widget.attrs['class'] = 'input'


class AlarmsSettingsForm(_SettingsForm):
    class Meta(_SettingsForm.Meta):
        fields = ('alarms_enabled',)


class TemperatureSettingsForm(_SettingsForm):
    class Meta(_SettingsForm.Meta):
        fields = ('temp_min_c', 'temp_max_c')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['temp_min_c'].widget.attrs.update({'step': '0.1', 'inputmode': 'decimal'})
        self.fields['temp_max_c'].widget.attrs.update({'step': '0.1', 'inputmode': 'decimal'})

    def clean(self):
        cleaned = super().clean()
        low = cleaned.get('temp_min_c')
        high = cleaned.get('temp_max_c')
        if low is not None and high is not None and low >= high:
            self.add_error('temp_max_c', 'Gornja granica mora biti viša od donje.')
        return cleaned


class OrganizationTaskSettingsForm(forms.ModelForm):
    weekday = forms.TypedChoiceField(
        label='Dan u nedelji',
        choices=WEEKDAYS,
        coerce=int,
        empty_value=None,
        required=False,
        widget=forms.Select(attrs={'class': 'input'}),
    )
    monthday = forms.IntegerField(
        label='Dan u mesecu',
        required=False,
        widget=forms.NumberInput(attrs={
            'class': 'input',
            'min': '1',
            'max': '28',
            'inputmode': 'numeric',
        }),
    )
    due_time = forms.TimeField(
        label='Rok izvršavanja',
        required=False,
        input_formats=['%H:%M', '%H:%M:%S'],
        widget=forms.TimeInput(format='%H:%M', attrs={'class': 'input', 'type': 'time'}),
        help_text='Do kada zaposleni treba da završi zadatak (isti dan kao pojavljivanje).',
    )
    appear_time = forms.TimeField(
        label='Vreme pojavljivanja',
        required=False,
        input_formats=['%H:%M', '%H:%M:%S'],
        widget=forms.TimeInput(format='%H:%M', attrs={'class': 'input', 'type': 'time'}),
        help_text=(
            'Od kog trenutka se zadatak nudi zaposlenima. '
            'Prazno = dostupan od početka perioda. Ne sme biti posle roka.'
        ),
    )
    checklist = forms.CharField(
        label='Checklista',
        required=False,
        help_text='Jedna stavka po redu. Redosled = redosled linija.',
        widget=forms.Textarea(attrs={
            'class': 'input',
            'rows': 4,
            'placeholder': 'npr.\nOčisti frižider\nOperi podove',
        }),
    )

    class Meta:
        model = OrganizationTask
        fields = ('enabled', 'weekday', 'monthday', 'due_time', 'appear_time')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        cadence = self.instance.definition.cadence
        self.fields['enabled'].required = False
        self.fields['enabled'].label = 'Uključen'
        if cadence != TaskDefinition.Cadence.WEEKLY:
            self.fields.pop('weekday')
        else:
            self.fields['weekday'].required = True
            if not self.is_bound and self.instance.weekday is None:
                self.initial['weekday'] = self.instance.definition.weekday
        if cadence != TaskDefinition.Cadence.MONTHLY:
            self.fields.pop('monthday')
        else:
            self.fields['monthday'].required = True
            if not self.is_bound and self.instance.monthday is None:
                self.initial['monthday'] = self.instance.definition.monthday
        if (
            not self.is_bound
            and self.instance.due_time is None
            and self.instance.definition.due_time is not None
        ):
            self.initial['due_time'] = self.instance.definition.due_time

        from ops.hygiene_periodic import checklist_template_for, is_hygiene_periodic_definition

        supports_appear = is_hygiene_periodic_definition(self.instance.definition)
        if not supports_appear:
            self.fields.pop('appear_time', None)
            self.fields.pop('checklist', None)
        else:
            if (
                not self.is_bound
                and self.instance.appear_time is None
                and self.instance.definition.appear_time is not None
            ):
                self.initial['appear_time'] = self.instance.definition.appear_time
            if not self.is_bound:
                labels = [
                    item.label
                    for item in checklist_template_for(
                        self.instance.definition,
                        self.instance.organization,
                    )
                ]
                self.initial['checklist'] = '\n'.join(labels)

    def clean_weekday(self):
        value = self.cleaned_data.get('weekday')
        if value is None:
            raise forms.ValidationError('Izaberi dan u nedelji.')
        if value < 0 or value > 6:
            raise forms.ValidationError('Dan u nedelji mora biti od ponedeljka do nedelje.')
        return value

    def clean_monthday(self):
        value = self.cleaned_data.get('monthday')
        if value is None:
            raise forms.ValidationError('Upiši dan u mesecu.')
        if value < 1 or value > 28:
            raise forms.ValidationError('Dan u mesecu mora biti od 1 do 28.')
        return value

    def clean(self):
        cleaned = super().clean()
        appear = cleaned.get('appear_time')
        due = cleaned.get('due_time')
        if appear is not None and due is not None and appear > due:
            self.add_error(
                'appear_time',
                'Vreme pojavljivanja ne sme biti posle roka izvršavanja.',
            )
        return cleaned

    def checklist_lines(self):
        if 'checklist' not in self.fields:
            return None
        raw = self.cleaned_data.get('checklist') or ''
        return [line.strip() for line in raw.splitlines() if line.strip()]


class CustomOrganizationTaskForm(forms.Form):
    title = forms.CharField(
        label='Naziv',
        max_length=200,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    enabled = forms.BooleanField(
        label='Uključen',
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={'class': 'input-check'}),
    )
    cadence = forms.ChoiceField(
        label='Ritam',
        choices=(
            (TaskDefinition.Cadence.DAILY, 'Dnevno'),
            (TaskDefinition.Cadence.WEEKLY, 'Nedeljno'),
            (TaskDefinition.Cadence.MONTHLY, 'Mesečno'),
        ),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    weekday = forms.TypedChoiceField(
        label='Dan u nedelji',
        choices=WEEKDAYS,
        coerce=int,
        empty_value=None,
        required=False,
        widget=forms.Select(attrs={'class': 'input'}),
    )
    monthday = forms.IntegerField(
        label='Dan u mesecu',
        required=False,
        widget=forms.NumberInput(attrs={
            'class': 'input',
            'min': '1',
            'max': '28',
            'inputmode': 'numeric',
        }),
    )
    appear_time = forms.TimeField(
        label='Vreme pojavljivanja',
        required=False,
        input_formats=['%H:%M', '%H:%M:%S'],
        widget=forms.TimeInput(format='%H:%M', attrs={'class': 'input', 'type': 'time'}),
        help_text=(
            'Od kog trenutka se zadatak nudi zaposlenima. '
            'Prazno = dostupan od početka perioda. Ne sme biti posle roka.'
        ),
    )
    due_time = forms.TimeField(
        label='Rok izvršavanja',
        required=False,
        input_formats=['%H:%M', '%H:%M:%S'],
        widget=forms.TimeInput(format='%H:%M', attrs={'class': 'input', 'type': 'time'}),
        help_text='Do kada zaposleni treba da završi zadatak (isti dan kao pojavljivanje).',
    )
    note_policy = forms.ChoiceField(
        label='Napomena',
        choices=TaskDefinition.NotePolicy.choices,
        initial=TaskDefinition.NotePolicy.NONE,
        widget=forms.Select(attrs={'class': 'input'}),
    )
    checklist = forms.CharField(
        label='Checklista',
        required=False,
        help_text='Jedna stavka po redu. Ostavi prazno ako ti ne treba.',
        widget=forms.Textarea(attrs={
            'class': 'input',
            'rows': 4,
            'placeholder': 'npr.\nProveri vitrinu\nObriši radnu površinu',
        }),
    )

    def clean_title(self):
        return ' '.join(self.cleaned_data['title'].split())

    def clean(self):
        cleaned = super().clean()
        cadence = cleaned.get('cadence')
        if cadence == TaskDefinition.Cadence.WEEKLY and cleaned.get('weekday') is None:
            self.add_error('weekday', 'Izaberi dan u nedelji.')
        if cadence == TaskDefinition.Cadence.MONTHLY and cleaned.get('monthday') is None:
            self.add_error('monthday', 'Upiši dan u mesecu.')
        if cadence == TaskDefinition.Cadence.MONTHLY:
            monthday = cleaned.get('monthday')
            if monthday is not None and (monthday < 1 or monthday > 28):
                self.add_error('monthday', 'Dan u mesecu mora biti od 1 do 28.')
        if cadence != TaskDefinition.Cadence.WEEKLY:
            cleaned['weekday'] = None
        if cadence != TaskDefinition.Cadence.MONTHLY:
            cleaned['monthday'] = None
        appear = cleaned.get('appear_time')
        due = cleaned.get('due_time')
        if appear is not None and due is not None and appear > due:
            self.add_error(
                'appear_time',
                'Vreme pojavljivanja ne sme biti posle roka izvršavanja.',
            )
        return cleaned

    def checklist_lines(self):
        raw = self.cleaned_data.get('checklist') or ''
        return [line.strip() for line in raw.splitlines() if line.strip()]


class SensorSettingsForm(_SettingsForm):
    class Meta(_SettingsForm.Meta):
        fields = ('sensor_stale_minutes',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['sensor_stale_minutes'].widget.attrs.update({'min': '1', 'max': '180'})


class RoomForm(forms.Form):
    name = forms.CharField(
        label='Naziv prostorije',
        max_length=80,
        widget=forms.TextInput(attrs={'placeholder': 'npr. Kuhinja, Bar, Magacin'}),
    )

    def __init__(self, *args, organization=None, room=None, **kwargs):
        self.organization = organization
        self.room = room
        super().__init__(*args, **kwargs)
        self.fields['name'].widget.attrs['class'] = 'input'

    def clean_name(self):
        name = ' '.join(self.cleaned_data['name'].split())
        if not name:
            raise forms.ValidationError('Upiši naziv prostorije.')
        if self.organization is not None:
            clash = Room.objects.filter(
                organization=self.organization,
                name__iexact=name,
            )
            if self.room is not None:
                clash = clash.exclude(pk=self.room.pk)
            if clash.exists():
                raise forms.ValidationError('Lokacija već ima prostoriju sa tim nazivom.')
        return name


class MeasurementPositionForm(forms.Form):
    """Nova merna pozicija. ID uređaja je prazan dok objekat meri ručno."""

    room = forms.ModelChoiceField(
        label='Prostorija',
        queryset=Room.objects.none(),
        empty_label='Izaberite prostoriju',
        help_text='Prostorije se dodaju u podešavanjima lokacije.',
    )
    name = forms.CharField(label='Ime', max_length=80)
    description = forms.CharField(
        label='Opis',
        required=False,
        max_length=400,
        widget=forms.Textarea(attrs={'rows': 3}),
    )
    device_id = forms.CharField(label='ID uređaja', required=False, max_length=64)
    temp_min_c = forms.DecimalField(
        label='Od (°C)',
        max_digits=5,
        decimal_places=1,
        validators=[MinValueValidator(Decimal('-40')), MaxValueValidator(Decimal('40'))],
        widget=forms.NumberInput(attrs={'step': '0.1', 'inputmode': 'decimal'}),
    )
    temp_max_c = forms.DecimalField(
        label='Do (°C)',
        max_digits=5,
        decimal_places=1,
        validators=[MinValueValidator(Decimal('-40')), MaxValueValidator(Decimal('40'))],
        widget=forms.NumberInput(attrs={'step': '0.1', 'inputmode': 'decimal'}),
    )

    def __init__(self, *args, organization=None, **kwargs):
        self.organization = organization
        default_min, default_max = _org_default_temp_limits(organization)
        if 'initial' not in kwargs:
            kwargs['initial'] = {}
        kwargs['initial'].setdefault('temp_min_c', default_min)
        kwargs['initial'].setdefault('temp_max_c', default_max)
        super().__init__(*args, **kwargs)
        rooms = Room.objects.none()
        if organization is not None:
            rooms = organization.rooms.order_by('sort_order', 'name', 'pk')
        self.fields['room'].queryset = rooms
        if not rooms.exists():
            self.fields['room'].help_text = 'Prvo dodaj prostoriju u Podešavanja → Lokacije.'
        for field in self.fields.values():
            field.widget.attrs['class'] = 'input'
        self.fields['device_id'].help_text = 'Prazno ako nema uređaja. Ručni unos ostaje u oba slučaja.'
        help_limits = f'Podrazumevano za objekat: {default_min}–{default_max} °C'
        self.fields['temp_min_c'].help_text = help_limits
        self.fields['temp_max_c'].help_text = help_limits

    def clean_name(self):
        name = ' '.join(self.cleaned_data['name'].split())
        if self.organization is None:
            return name
        room = self.cleaned_data.get('room')
        clash = ColdSpot.objects.filter(
            organization=self.organization,
            label__iexact=name,
            room=room,
        )
        if clash.exists():
            raise forms.ValidationError('Već postoji merna pozicija sa tim imenom u toj prostoriji.')
        return name

    def clean_description(self):
        return (self.cleaned_data.get('description') or '').strip()

    def clean_device_id(self):
        device_id = (self.cleaned_data.get('device_id') or '').strip()
        if device_id and self.organization is not None and ColdSpot.objects.filter(
            organization=self.organization,
            device_id__iexact=device_id,
        ).exists():
            raise forms.ValidationError('Ovaj ID uređaja je već vezan za drugu poziciju.')
        return device_id

    def clean(self):
        cleaned = super().clean()
        low = cleaned.get('temp_min_c')
        high = cleaned.get('temp_max_c')
        if low is not None and high is not None and low >= high:
            self.add_error('temp_max_c', 'Gornja granica (do) mora biti viša od donje (od).')
        return cleaned


class ColdSpotConfigForm(forms.ModelForm):
    """Granice i priprema nadzora po mernoj poziciji."""

    class Meta:
        model = ColdSpot
        fields = (
            'room',
            'temp_min_c',
            'temp_max_c',
            'monitoring_enabled',
            'expected_interval_minutes',
            'alarm_tolerance_minutes',
            'recovery_good_readings',
            'missing_reading_threshold_minutes',
        )

    def __init__(self, *args, organization=None, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)
        org = organization or getattr(self.instance, 'organization', None)
        default_min, default_max = _org_default_temp_limits(org)
        rooms = Room.objects.none()
        if org is not None:
            rooms = org.rooms.order_by('sort_order', 'name', 'pk')
        self.fields['room'].queryset = rooms
        self.fields['room'].required = True
        self.fields['room'].label = 'Prostorija'
        self.fields['room'].empty_label = 'Izaberite prostoriju'
        self.fields['room'].help_text = 'Prostorije se dodaju u podešavanjima lokacije.'
        for name, field in self.fields.items():
            if name == 'monitoring_enabled':
                field.label = 'Automatski monitoring (IoT)'
                continue
            field.widget.attrs['class'] = 'input'
        self.fields['temp_min_c'].required = False
        self.fields['temp_max_c'].required = False
        self.fields['temp_min_c'].label = 'Od (°C)'
        self.fields['temp_max_c'].label = 'Do (°C)'
        help_limits = f'Podrazumevano za objekat: {default_min}–{default_max} °C'
        self.fields['temp_min_c'].help_text = help_limits
        self.fields['temp_max_c'].help_text = help_limits
        # Ako pozicija još nema sopstvene granice, odmah prikaži podrazumevane.
        if not self.is_bound:
            if self.instance.temp_min_c is None:
                self.initial['temp_min_c'] = default_min
            if self.instance.temp_max_c is None:
                self.initial['temp_max_c'] = default_max
        self.fields['temp_min_c'].widget.attrs.update({'step': '0.1', 'inputmode': 'decimal'})
        self.fields['temp_max_c'].widget.attrs.update({'step': '0.1', 'inputmode': 'decimal'})
        self.fields['expected_interval_minutes'].label = 'Očekivani interval (min)'
        self.fields['alarm_tolerance_minutes'].label = 'Tolerancija pre alarma (min)'
        self.fields['recovery_good_readings'].label = 'Dobra merenja za oporavak'
        self.fields['missing_reading_threshold_minutes'].label = 'Prag nedostajućih (min)'
        for name in (
            'expected_interval_minutes',
            'alarm_tolerance_minutes',
            'recovery_good_readings',
            'missing_reading_threshold_minutes',
        ):
            self.fields[name].widget.attrs.update({'inputmode': 'numeric'})

    def clean(self):
        cleaned = super().clean()
        low = cleaned.get('temp_min_c')
        high = cleaned.get('temp_max_c')
        if (low is None) ^ (high is None):
            self.add_error('temp_max_c', 'Upiši obe granice (od i do) ili ostavi prazno.')
        elif low is not None and high is not None and low >= high:
            self.add_error('temp_max_c', 'Gornja granica (do) mora biti viša od donje (od).')
        # Initial prikazuje org default kad su granice None. Ne materijalizuj ih
        # pri čuvanju (npr. samo promena prostorije) — to bi lažno tražilo razlog.
        elif (
            self.instance.pk
            and self.instance.temp_min_c is None
            and self.instance.temp_max_c is None
            and low is not None
            and high is not None
        ):
            org = self.organization or getattr(self.instance, 'organization', None)
            default_min, default_max = _org_default_temp_limits(org)
            if Decimal(low) == Decimal(default_min) and Decimal(high) == Decimal(default_max):
                cleaned['temp_min_c'] = None
                cleaned['temp_max_c'] = None
        return cleaned


class _CompanyMemberLocationsMixin:
    def _setup_location_fields(self, company):
        locations = Organization.objects.none()
        if company is not None:
            locations = company.locations.order_by('name', 'pk')
        self.fields['locations'].queryset = locations
        self.fields['locations'].widget.attrs['class'] = 'check-list'
        self.fields['all_locations'].widget.attrs['class'] = 'input-check'

    def _clean_location_scope(self, cleaned):
        from organizations.roles import COMPANY_WIDE_ROLES
        role = cleaned.get('role')
        all_locations = bool(cleaned.get('all_locations'))
        locations = list(cleaned.get('locations') or [])
        if role in COMPANY_WIDE_ROLES:
            cleaned['all_locations'] = True
            cleaned['locations'] = []
            return cleaned
        if all_locations:
            cleaned['locations'] = []
            return cleaned
        if not locations:
            self.add_error('locations', 'Izaberi bar jednu lokaciju ili uključi sve lokacije.')
        return cleaned

    def _apply_role_choices(self, actor, company, *, current_role=None):
        from organizations.members import membership_role_choices_for_actor
        if actor is None:
            return
        self.fields['role'].choices = membership_role_choices_for_actor(
            actor,
            company,
            current_role=current_role,
        )


class CompanyMemberForm(_CompanyMemberLocationsMixin, forms.Form):
    """Novi korisnik u firmi."""

    first_name = forms.CharField(label='Ime', max_length=150, required=False)
    last_name = forms.CharField(label='Prezime', max_length=150, required=False)
    username = forms.CharField(label='Korisničko ime', max_length=150)
    email = forms.EmailField(label='E-pošta', required=False)
    phone = forms.CharField(label='Telefon', max_length=40, required=False)
    role = forms.ChoiceField(
        label='Uloga',
        choices=Membership.Role.choices,
    )
    all_locations = forms.BooleanField(
        label='Sve lokacije firme',
        required=False,
        help_text='Isključi da ograničiš nalog na izabrane lokale.',
    )
    locations = forms.ModelMultipleChoiceField(
        label='Lokacije',
        queryset=Organization.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text='Označi lokale kojima korisnik sme da pristupi.',
    )
    password1 = forms.CharField(
        label='Lozinka',
        widget=forms.PasswordInput,
    )
    password2 = forms.CharField(
        label='Ponovi lozinku',
        widget=forms.PasswordInput,
    )

    def __init__(self, *args, company=None, actor=None, **kwargs):
        self.company = company
        self.actor = actor
        super().__init__(*args, **kwargs)
        self._setup_location_fields(company)
        self._apply_role_choices(actor, company)
        for name, field in self.fields.items():
            if name in ('locations', 'all_locations'):
                continue
            field.widget.attrs['class'] = 'input'
        self.fields['username'].widget.attrs.update({
            'autocapitalize': 'none',
            'spellcheck': 'false',
            'autocomplete': 'off',
        })
        self.fields['password1'].widget.attrs['autocomplete'] = 'new-password'
        self.fields['password2'].widget.attrs['autocomplete'] = 'new-password'
        if not self.is_bound:
            self.initial.setdefault('role', Membership.Role.STAFF)

    def clean_username(self):
        from accounts.models import User
        username = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('Korisničko ime je zauzeto.')
        return username

    def clean_first_name(self):
        return ' '.join((self.cleaned_data.get('first_name') or '').split())

    def clean_last_name(self):
        return ' '.join((self.cleaned_data.get('last_name') or '').split())

    def clean_phone(self):
        return ' '.join((self.cleaned_data.get('phone') or '').split())

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('password1') and cleaned.get('password2'):
            if cleaned['password1'] != cleaned['password2']:
                self.add_error('password2', 'Lozinke se ne poklapaju.')
        return self._clean_location_scope(cleaned)


class CompanyMemberEditForm(_CompanyMemberLocationsMixin, forms.Form):
    """Izmena člana firme."""

    first_name = forms.CharField(label='Ime', max_length=150, required=False)
    last_name = forms.CharField(label='Prezime', max_length=150, required=False)
    email = forms.EmailField(label='E-pošta', required=False)
    phone = forms.CharField(label='Telefon', max_length=40, required=False)
    role = forms.ChoiceField(label='Uloga', choices=Membership.Role.choices)
    all_locations = forms.BooleanField(
        label='Sve lokacije firme',
        required=False,
        help_text='Isključi da ograničiš nalog na izabrane lokale.',
    )
    locations = forms.ModelMultipleChoiceField(
        label='Lokacije',
        queryset=Organization.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text='Označi lokale kojima korisnik sme da pristupi.',
    )
    password1 = forms.CharField(
        label='Nova lozinka',
        required=False,
        widget=forms.PasswordInput,
        help_text='Ostavi prazno ako ne menjaš lozinku.',
    )
    password2 = forms.CharField(
        label='Ponovi lozinku',
        required=False,
        widget=forms.PasswordInput,
    )

    def __init__(
        self,
        *args,
        company=None,
        membership=None,
        member_user=None,
        actor=None,
        current_role=None,
        **kwargs,
    ):
        self.company = company
        self.membership = membership
        self.member_user = member_user or (membership.user if membership is not None else None)
        self.actor = actor
        super().__init__(*args, **kwargs)
        self._setup_location_fields(company)
        role = current_role
        if role is None and membership is not None:
            role = membership.role
        self._apply_role_choices(actor, company, current_role=role)
        for name, field in self.fields.items():
            if name in ('locations', 'all_locations'):
                continue
            field.widget.attrs['class'] = 'input'
        self.fields['password1'].widget.attrs['autocomplete'] = 'new-password'
        self.fields['password2'].widget.attrs['autocomplete'] = 'new-password'

    def clean_first_name(self):
        return ' '.join((self.cleaned_data.get('first_name') or '').split())

    def clean_last_name(self):
        return ' '.join((self.cleaned_data.get('last_name') or '').split())

    def clean_phone(self):
        return ' '.join((self.cleaned_data.get('phone') or '').split())

    def clean(self):
        cleaned = super().clean()
        pwd1 = cleaned.get('password1') or ''
        pwd2 = cleaned.get('password2') or ''
        if pwd1 or pwd2:
            if pwd1 != pwd2:
                self.add_error('password2', 'Lozinke se ne poklapaju.')
        return self._clean_location_scope(cleaned)
