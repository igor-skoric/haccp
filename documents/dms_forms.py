"""Forme za admin DMS (platform hub)."""

from django import forms

from .models import (
    DMS_CLIENT_EXTENSIONS,
    DMS_LIBRARY_EXTENSIONS,
    DocumentLibraryCategory,
    DocumentVariable,
    ManagedDocument,
)


class _FileExtMixin:
    allowed = ()

    def clean_file(self):
        uploaded = self.cleaned_data.get('file')
        if uploaded is None:
            return uploaded
        name = (getattr(uploaded, 'name', '') or '').lower()
        ext = name.rsplit('.', 1)[-1] if '.' in name else ''
        if ext not in self.allowed:
            raise forms.ValidationError(
                'Dozvoljeni formati: '
                + ', '.join(x.upper() for x in self.allowed)
                + '.'
            )
        if getattr(uploaded, 'size', 0) > 25 * 1024 * 1024:
            raise forms.ValidationError('Fajl je veći od 25 MB.')
        return uploaded


class LibraryDocumentForm(_FileExtMixin, forms.Form):
    allowed = DMS_LIBRARY_EXTENSIONS

    code = forms.CharField(
        label='Šifra',
        max_length=40,
        widget=forms.TextInput(attrs={'class': 'input', 'placeholder': 'npr. PR-01'}),
    )
    title = forms.CharField(
        label='Naziv',
        max_length=200,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    category = forms.ModelChoiceField(
        label='Kategorija',
        queryset=DocumentLibraryCategory.objects.filter(is_active=True),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    description = forms.CharField(
        label='Opis',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 3}),
    )
    note = forms.CharField(
        label='Napomena',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )
    file = forms.FileField(
        label='Fajl (DOCX/PDF)',
        required=False,
        widget=forms.ClearableFileInput(attrs={
            'class': 'input',
            'accept': '.pdf,.docx',
        }),
    )


class LibraryMetadataForm(forms.Form):
    code = forms.CharField(
        label='Šifra',
        max_length=40,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    title = forms.CharField(
        label='Naziv',
        max_length=200,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    category = forms.ModelChoiceField(
        label='Kategorija',
        queryset=DocumentLibraryCategory.objects.filter(is_active=True),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    description = forms.CharField(
        label='Opis',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 3}),
    )
    note = forms.CharField(
        label='Napomena',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )


class LibraryVersionForm(_FileExtMixin, forms.Form):
    allowed = DMS_LIBRARY_EXTENSIONS

    file = forms.FileField(
        label='Novi fajl',
        widget=forms.ClearableFileInput(attrs={
            'class': 'input',
            'accept': '.pdf,.docx',
        }),
    )
    change_note = forms.CharField(
        label='Napomena verzije',
        required=False,
        widget=forms.TextInput(attrs={'class': 'input', 'placeholder': 'Šta je izmenjeno'}),
    )
    make_current = forms.BooleanField(
        label='Odmah označi kao važeću',
        required=False,
        initial=False,
    )


class CategoryForm(forms.Form):
    code = forms.SlugField(
        label='Šifra',
        max_length=40,
        widget=forms.TextInput(attrs={'class': 'input', 'placeholder': 'npr. politika'}),
    )
    name = forms.CharField(
        label='Naziv',
        max_length=120,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    description = forms.CharField(
        label='Opis',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )


class AssignFromLibraryForm(forms.Form):
    library_document = forms.ModelChoiceField(
        label='Šablon iz biblioteke',
        queryset=ManagedDocument.objects.filter(
            status=ManagedDocument.TemplateStatus.ACTIVE,
        ).select_related('category'),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    organization = forms.ModelChoiceField(
        label='Lokacija (opciono)',
        required=False,
        queryset=None,
        widget=forms.Select(attrs={'class': 'input'}),
        empty_label='Nivo firme',
    )
    activate = forms.BooleanField(
        label='Objavi klijentu odmah',
        required=False,
        initial=True,
        help_text='Aktiviran dokument se vidi na Opšti dokumenti (pregled/preuzimanje).',
    )

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        from organizations.models import Organization
        if company is not None:
            self.fields['organization'].queryset = company.locations.order_by('name')
        else:
            self.fields['organization'].queryset = Organization.objects.none()


class ClientOnlyDocumentForm(_FileExtMixin, forms.Form):
    allowed = DMS_CLIENT_EXTENSIONS

    title = forms.CharField(
        label='Naziv',
        max_length=200,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    code = forms.CharField(
        label='Šifra',
        required=False,
        max_length=40,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    category = forms.ModelChoiceField(
        label='Kategorija',
        required=False,
        queryset=DocumentLibraryCategory.objects.filter(is_active=True),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    organization = forms.ModelChoiceField(
        label='Lokacija (opciono)',
        required=False,
        queryset=None,
        widget=forms.Select(attrs={'class': 'input'}),
        empty_label='Nivo firme',
    )
    description = forms.CharField(
        label='Opis',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )
    file = forms.FileField(
        label='Fajl (DOCX/PDF)',
        widget=forms.ClearableFileInput(attrs={
            'class': 'input',
            'accept': '.pdf,.docx',
        }),
    )

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        from organizations.models import Organization
        if company is not None:
            self.fields['organization'].queryset = company.locations.order_by('name')
        else:
            self.fields['organization'].queryset = Organization.objects.none()


class ClientMetadataForm(forms.Form):
    title = forms.CharField(
        label='Naziv',
        max_length=200,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    code = forms.CharField(
        label='Šifra',
        required=False,
        max_length=40,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    category = forms.ModelChoiceField(
        label='Kategorija',
        required=False,
        queryset=DocumentLibraryCategory.objects.filter(is_active=True),
        widget=forms.Select(attrs={'class': 'input'}),
    )
    organization = forms.ModelChoiceField(
        label='Lokacija (opciono)',
        required=False,
        queryset=None,
        widget=forms.Select(attrs={'class': 'input'}),
        empty_label='Nivo firme',
    )
    description = forms.CharField(
        label='Opis',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        from organizations.models import Organization
        if company is not None:
            self.fields['organization'].queryset = company.locations.order_by('name')
        else:
            self.fields['organization'].queryset = Organization.objects.none()


class ClientVersionForm(_FileExtMixin, forms.Form):
    allowed = DMS_CLIENT_EXTENSIONS

    file = forms.FileField(
        label='Novi fajl (zamena)',
        widget=forms.ClearableFileInput(attrs={
            'class': 'input',
            'accept': '.pdf,.docx',
        }),
    )
    change_note = forms.CharField(
        label='Napomena verzije',
        required=False,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    make_current = forms.BooleanField(
        label='Odmah označi kao važeću',
        required=False,
        initial=True,
        help_text='Nova verzija postaje važeća i vidi se klijentu ako je dokument aktivan.',
    )


class VariableForm(forms.Form):
    key = forms.SlugField(
        label='Ključ',
        max_length=80,
        widget=forms.TextInput(attrs={'class': 'input', 'placeholder': 'npr. custom_field'}),
    )
    label = forms.CharField(
        label='Naziv',
        max_length=160,
        widget=forms.TextInput(attrs={'class': 'input'}),
    )
    description = forms.CharField(
        label='Opis',
        required=False,
        widget=forms.Textarea(attrs={'class': 'input', 'rows': 2}),
    )
    value_kind = forms.ChoiceField(
        label='Tip',
        choices=DocumentVariable.ValueKind.choices,
        widget=forms.Select(attrs={'class': 'input'}),
    )
