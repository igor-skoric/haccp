import re

from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.db import transaction

from organizations.locations import create_location
from organizations.models import Company, Industry

from .models import User


class ProfileForm(forms.ModelForm):
    """Osnovni podaci naloga koje korisnik sam menja."""

    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'email', 'phone')
        labels = {
            'first_name': 'Ime',
            'last_name': 'Prezime',
            'email': 'E-pošta',
            'phone': 'Telefon',
        }
        error_messages = {
            'email': {'required': 'Upiši e-poštu.'},
            'phone': {'required': 'Upiši broj telefona.'},
            'first_name': {'required': 'Upiši ime.'},
            'last_name': {'required': 'Upiši prezime.'},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.required = True
            field.widget.attrs['class'] = 'input'
        self.fields['first_name'].widget.attrs['autocomplete'] = 'given-name'
        self.fields['last_name'].widget.attrs['autocomplete'] = 'family-name'
        self.fields['email'].widget.attrs['autocomplete'] = 'email'
        self.fields['phone'].widget.attrs.update({
            'autocomplete': 'tel',
            'inputmode': 'tel',
        })

    def clean_first_name(self):
        return ' '.join(self.cleaned_data['first_name'].split())

    def clean_last_name(self):
        return ' '.join(self.cleaned_data['last_name'].split())

    def clean_email(self):
        email = self.cleaned_data['email'].strip()
        if not email:
            raise forms.ValidationError('Upiši e-poštu.')
        return email

    def clean_phone(self):
        phone = ' '.join(self.cleaned_data['phone'].split())
        digits = re.sub(r'\D', '', phone)
        if len(digits) < 8:
            raise forms.ValidationError('Upiši ispravan broj telefona.')
        return phone


class LoginForm(AuthenticationForm):
    error_messages = {
        'invalid_login': 'Korisničko ime ili lozinka nisu tačni.',
        'inactive': 'Ovaj nalog je neaktivan.',
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].label = 'Korisničko ime'
        self.fields['password'].label = 'Lozinka'
        for field in self.fields.values():
            field.widget.attrs['class'] = 'input'
        self.fields['username'].widget.attrs.update({
            'autocomplete': 'username',
            'autocapitalize': 'none',
            'spellcheck': 'false',
            'autofocus': True,
        })
        self.fields['password'].widget.attrs['autocomplete'] = 'current-password'


class RegistrationForm(forms.Form):
    company_name = forms.CharField(label='Naziv firme', max_length=200)
    first_name = forms.CharField(label='Ime', max_length=150)
    last_name = forms.CharField(label='Prezime', max_length=150)
    username = forms.CharField(
        label='Korisničko ime',
        max_length=150,
        validators=[UnicodeUsernameValidator()],
    )
    email = forms.EmailField(
        label='E-pošta',
        error_messages={'required': 'Upiši e-poštu.'},
    )
    phone = forms.CharField(
        label='Telefon',
        max_length=40,
        error_messages={'required': 'Upiši broj telefona.'},
    )
    password1 = forms.CharField(label='Lozinka', widget=forms.PasswordInput)
    password2 = forms.CharField(label='Ponovite lozinku', widget=forms.PasswordInput)
    location_name = forms.CharField(label='Naziv', max_length=200)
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

    def __init__(self, *args, industry_code=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['industry'].queryset = Industry.objects.order_by('sort_order', 'name')
        if industry_code and not self.is_bound:
            industry = Industry.objects.filter(code=industry_code).first()
            if industry:
                self.fields['industry'].initial = industry.pk
        for field in self.fields.values():
            field.widget.attrs['class'] = 'input'
        self.fields['company_name'].widget.attrs.update({
            'autocomplete': 'organization',
            'autofocus': True,
        })
        self.fields['first_name'].widget.attrs['autocomplete'] = 'given-name'
        self.fields['last_name'].widget.attrs['autocomplete'] = 'family-name'
        self.fields['username'].widget.attrs.update({
            'autocomplete': 'username',
            'autocapitalize': 'none',
            'spellcheck': 'false',
        })
        self.fields['email'].widget.attrs['autocomplete'] = 'email'
        self.fields['phone'].widget.attrs.update({
            'autocomplete': 'tel',
            'inputmode': 'tel',
        })
        self.fields['password1'].widget.attrs['autocomplete'] = 'new-password'
        self.fields['password2'].widget.attrs['autocomplete'] = 'new-password'
        self.fields['address'].widget.attrs['autocomplete'] = 'street-address'

    def clean_company_name(self):
        return ' '.join(self.cleaned_data['company_name'].split())

    def clean_location_name(self):
        return ' '.join(self.cleaned_data['location_name'].split())

    def clean_address(self):
        address = ' '.join(self.cleaned_data['address'].split())
        if not address:
            raise forms.ValidationError('Upiši adresu lokacije.')
        return address

    def clean_email(self):
        email = self.cleaned_data['email'].strip()
        if not email:
            raise forms.ValidationError('Upiši e-poštu.')
        return email

    def clean_phone(self):
        phone = ' '.join(self.cleaned_data['phone'].split())
        digits = re.sub(r'\D', '', phone)
        if len(digits) < 8:
            raise forms.ValidationError('Upiši ispravan broj telefona.')
        return phone

    def clean_username(self):
        username = self.cleaned_data['username']
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('Korisničko ime je zauzeto.')
        return username

    def clean_password1(self):
        password = self.cleaned_data['password1']
        validate_password(password)
        return password

    def clean(self):
        cleaned = super().clean()
        password1 = cleaned.get('password1')
        password2 = cleaned.get('password2')
        if password1 and password2 and password1 != password2:
            self.add_error('password2', 'Lozinke se ne poklapaju.')
        return cleaned

    def save(self):
        data = self.cleaned_data
        with transaction.atomic():
            company = Company(name=data['company_name'])
            company.save()
            user = User(
                username=data['username'],
                email=data['email'],
                phone=data['phone'],
                first_name=data['first_name'],
                last_name=data['last_name'],
                role=User.Role.OWNER,
            )
            user.set_password(data['password1'])
            user.save()
            location = create_location(
                company,
                data['location_name'],
                data['industry'],
                data['address'],
            )
            user.organization = location
            user.save(update_fields=['organization'])
        return user
