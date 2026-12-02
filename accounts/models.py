from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    class Role(models.TextChoices):
        PLATFORM_ADMIN = 'platform_admin', 'Administrator platforme'
        OWNER = 'owner', 'Vlasnik'
        MANAGER = 'manager', 'Menadžer'
        STAFF = 'staff', 'Zaposleni'

    organization = models.ForeignKey(
        'organizations.Organization',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='members',
        help_text='Matična lokacija. Pristup ostalim lokacijama firme ide preko članstva.',
    )
    phone = models.CharField('telefon', max_length=40, blank=True, default='')
    role = models.CharField(
        max_length=32,
        choices=Role.choices,
        default=Role.STAFF,
    )

    class Meta:
        verbose_name = 'korisnik'
        verbose_name_plural = 'korisnici'

    def __str__(self):
        return self.get_full_name() or self.username

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from organizations.access import ensure_default_membership
        ensure_default_membership(self)
