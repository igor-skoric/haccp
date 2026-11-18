from django import forms

from .models import GENERAL_FILE_EXTENSIONS, OrganizationGeneralDocument


class GeneralDocumentUploadForm(forms.Form):
    file = forms.FileField(
        label='Fajl',
        widget=forms.ClearableFileInput(attrs={
            'class': 'input',
            'accept': '.pdf,.jpg,.jpeg,.png,.doc,.docx',
        }),
    )

    def clean_file(self):
        uploaded = self.cleaned_data['file']
        name = (getattr(uploaded, 'name', '') or '').lower()
        ext = name.rsplit('.', 1)[-1] if '.' in name else ''
        if ext not in GENERAL_FILE_EXTENSIONS:
            raise forms.ValidationError(
                'Dozvoljeni formati: PDF, JPG, PNG, DOC, DOCX.'
            )
        return uploaded


class CustomGeneralDocumentForm(GeneralDocumentUploadForm):
    title = forms.CharField(
        label='Naziv dokumenta',
        max_length=200,
        widget=forms.TextInput(attrs={
            'class': 'input',
            'placeholder': 'npr. Ugovor o zakupu',
        }),
    )

    field_order = ('title', 'file')
