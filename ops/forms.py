from django import forms
from django.db.models import Q

from accounts.models import User
from ops.models import ColdSpot, GoodsReceiptLine, TemperatureDutyObligation, TemperatureReading
from organizations.models import Membership


class TemperatureReadingForm(forms.Form):
    cold_spot = forms.ModelChoiceField(
        label='Merna tačka',
        queryset=ColdSpot.objects.none(),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    value_c = forms.DecimalField(
        label='Temperatura (°C)',
        max_digits=5,
        decimal_places=1,
        widget=forms.NumberInput(attrs={'class': 'input', 'step': '0.1'}),
    )
    manual_context = forms.ChoiceField(
        label='Razlog / kontekst unosa',
        required=False,
        choices=TemperatureReading.ManualContext.choices,
        widget=forms.Select(attrs={'class': 'input'}),
        help_text=(
            'Redovna evidencija za objekte bez senzora. '
            'Rezervni unos (kvar, napajanje, komunikacija) ne zatvara alarmnu epizodu.'
        ),
    )
    corrective_action = forms.CharField(
        label='Korektivna mera (ako je van granica)',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        if organization is not None:
            self.fields['cold_spot'].queryset = ColdSpot.objects.filter(
                organization=organization,
                is_active=True,
            )


class TemperatureDutyExemptionForm(forms.Form):
    """Dokumentovano izuzeće jedne TemperatureDutyObligation (B6)."""

    reason = forms.ChoiceField(
        label='Razlog izuzeća',
        choices=TemperatureDutyObligation.ExemptionReason.choices,
        widget=forms.Select(attrs={'class': 'input'}),
    )
    detail = forms.CharField(
        label='Obrazloženje',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
        help_text='Obavezno za „Drugi opravdani razlog“.',
    )

    def clean(self):
        cleaned = super().clean()
        reason = cleaned.get('reason')
        detail = (cleaned.get('detail') or '').strip()
        if reason == TemperatureDutyObligation.ExemptionReason.OTHER and not detail:
            self.add_error('detail', 'Za drugi razlog upiši obrazloženje.')
        cleaned['detail'] = detail
        return cleaned


class SpotTemperatureReadingForm(forms.Form):
    """Ručni OB-10 unos na detalju pozicije — bez biranja ColdSpot-a."""

    value_c = forms.DecimalField(
        label='Temperatura (°C)',
        max_digits=5,
        decimal_places=1,
        widget=forms.NumberInput(attrs={
            'class': 'input',
            'step': '0.1',
            'inputmode': 'decimal',
            'autocomplete': 'off',
        }),
    )
    manual_context = forms.ChoiceField(
        label='Razlog / kontekst unosa',
        required=False,
        choices=TemperatureReading.ManualContext.choices,
        widget=forms.Select(attrs={'class': 'input'}),
        help_text=(
            'Redovna evidencija za objekte bez senzora. '
            'Rezervni unos (kvar, napajanje, komunikacija) ne zatvara alarmnu epizodu.'
        ),
    )
    corrective_action = forms.CharField(
        label='Korektivna mera (ako je van granica)',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )


class MissedExplainForm(forms.Form):
    reason = forms.CharField(
        label='Razlog propuštanja',
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 3}),
    )
    follow_up = forms.CharField(
        label='Šta je naknadno preduzeto',
        required=False,
        widget=forms.Textarea(attrs={
            'class': 'input',
            'rows': 3,
            'placeholder': 'Opciono — mere koje su preduzete nakon propusta',
        }),
    )


class MissedReviewForm(forms.Form):
    review_note = forms.CharField(
        label='Napomena pregleda',
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 3}),
    )


class CorrectiveActionForm(forms.Form):
    corrective_action = forms.CharField(
        label='Korektivna mera',
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 3}),
    )


class AlarmReactionForm(forms.Form):
    """Jedno polje — kompatibilno sa record_alarm_reaction(note=...)."""

    note = forms.CharField(
        label='Reakcija',
        widget=forms.Textarea(attrs={
            'class': 'input',
            'rows': 4,
            'placeholder': 'Šta si zatekao, šta si preduzeo, napomena…',
        }),
    )


class AlarmAdministrativeClosureForm(forms.Form):
    """A2f: administrativno zatvaranje — nije temperaturna normalizacija."""

    reason = forms.CharField(
        label='Razlog zatvaranja',
        widget=forms.Textarea(attrs={
            'class': 'input',
            'rows': 3,
            'placeholder': 'npr. Trajno uklanjanje frižidera / zamena nepopravljive opreme…',
        }),
    )
    food_disposition = forms.CharField(
        label='Postupanje sa hranom',
        widget=forms.Textarea(attrs={
            'class': 'input',
            'rows': 3,
            'placeholder': 'Šta je urađeno sa hranom, ili obrazloženje ako hrane nije bilo…',
        }),
    )
    actions_taken = forms.CharField(
        label='Preduzete aktivnosti',
        widget=forms.Textarea(attrs={
            'class': 'input',
            'rows': 3,
            'placeholder': 'Koje mere su preduzete u vezi sa opremom i rizikom…',
        }),
    )
    deactivate_spot = forms.BooleanField(
        label='Deaktiviraj mernu poziciju (trajno povlačenje opreme)',
        required=False,
        widget=forms.CheckboxInput(attrs={'class': 'checkbox'}),
        help_text=(
            'Zatvara i ostale otvorene alarme na istoj poziciji, zatim deaktivira poziciju. '
            'Koristi samo kada oprema više nije u upotrebi.'
        ),
    )


class ReceivingVerifyForm(forms.Form):
    verifier_role = forms.CharField(
        label='Funkcija',
        max_length=120,
        widget=forms.TextInput(attrs={'class': 'input', 'placeholder': 'npr. Odgovorno lice'}),
    )


class ReceivingCancelForm(forms.Form):
    """Otkazivanje otvorenog prijema. Razlog je obavezan kada prijem ima stavke."""

    cancellation_reason = forms.CharField(
        label='Razlog otkazivanja',
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={
            'class': 'input',
            'placeholder': 'npr. Otvoreno greškom',
        }),
    )
    confirm_cancel = forms.BooleanField(
        label='Potvrđujem otkazivanje',
        required=True,
        error_messages={'required': 'Potvrdi otkazivanje da nastaviš.'},
    )

    def __init__(self, *args, require_reason=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.require_reason = bool(require_reason)
        if self.require_reason:
            self.fields['cancellation_reason'].required = True
            self.fields['cancellation_reason'].error_messages['required'] = (
                'Upiši razlog otkazivanja.'
            )

    def clean_cancellation_reason(self):
        return (self.cleaned_data.get('cancellation_reason') or '').strip()


class GoodsReceiptLineForm(forms.Form):
    raw_material = forms.CharField(
        label='Sirovina',
        max_length=200,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    manufacturer = forms.CharField(
        label='Proizvođač',
        max_length=200,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    lot_number = forms.CharField(
        label='LOT broj',
        max_length=120,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    quantity = forms.CharField(
        label='Količina',
        max_length=80,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    visual_check = forms.ChoiceField(
        label='Vizuelna kontrola',
        choices=GoodsReceiptLine.Check.choices,
        widget=forms.Select(attrs={'class': 'input'}),
    )
    product_safety = forms.ChoiceField(
        label='Bezbednost proizvoda',
        choices=GoodsReceiptLine.Check.choices,
        widget=forms.Select(attrs={'class': 'input'}),
    )
    note = forms.CharField(
        label='Napomena',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )


def _org_member_queryset(organization):
    if organization is None:
        return User.objects.none()
    member_ids = Membership.objects.filter(
        company_id=organization.company_id,
        role__in=(
            Membership.Role.OWNER,
            Membership.Role.MANAGER,
            Membership.Role.STAFF,
        ),
    ).filter(
        Q(location__isnull=True) | Q(location_id=organization.pk)
    ).values('user_id')
    return User.objects.filter(
        Q(pk__in=member_ids) | Q(organization=organization),
        role__in=(User.Role.OWNER, User.Role.MANAGER, User.Role.STAFF),
    ).distinct().order_by('first_name', 'last_name', 'username')


class CorrectiveDraftForm(forms.Form):
    """Ručni nacrt / uređivanje nacrta OB-01."""

    nonconformity_description = forms.CharField(
        label='Opis neusaglašenosti',
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 3}),
    )
    food_impact_assessment = forms.CharField(
        label='Procena uticaja na bezbednost hrane',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )
    immediate_actions = forms.CharField(
        label='Odmah preduzete radnje',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )
    planned_action = forms.CharField(
        label='Planirana korektivna mera',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )
    responsible_user = forms.ModelChoiceField(
        label='Odgovorno lice',
        required=False,
        queryset=User.objects.none(),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    due_at = forms.DateTimeField(
        label='Rok',
        required=False,
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M', '%d.%m.%Y. %H:%M'],
        widget=forms.DateTimeInput(
            attrs={'class': 'input', 'type': 'datetime-local'},
            format='%Y-%m-%dT%H:%M',
        ),
    )

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['responsible_user'].queryset = _org_member_queryset(organization)
        self.fields['due_at'].localize = False


class CorrectiveOpenForm(forms.Form):
    """Obavezna polja za Nacrt → Otvoreno."""

    food_impact_assessment = forms.CharField(
        label='Procena uticaja na bezbednost hrane',
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )
    planned_action = forms.CharField(
        label='Planirana korektivna mera',
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )
    responsible_user = forms.ModelChoiceField(
        label='Odgovorno lice',
        queryset=User.objects.none(),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    due_at = forms.DateTimeField(
        label='Rok',
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M', '%d.%m.%Y. %H:%M'],
        widget=forms.DateTimeInput(
            attrs={'class': 'input', 'type': 'datetime-local'},
            format='%Y-%m-%dT%H:%M',
        ),
    )
    immediate_actions = forms.CharField(
        label='Odmah preduzete radnje',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['responsible_user'].queryset = _org_member_queryset(organization)
        self.fields['due_at'].localize = False


class CorrectiveExecuteForm(forms.Form):
    execution_note = forms.CharField(
        label='Opis izvršenja',
        widget=forms.Textarea(attrs={
            'class': 'input',
            'rows': 3,
            'placeholder': 'Šta je urađeno…',
        }),
    )


class CorrectiveVerifyForm(forms.Form):
    note = forms.CharField(
        label='Napomena verifikacije',
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 3}),
    )
