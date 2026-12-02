from django.core.exceptions import ValidationError
from django.utils import timezone

from ops.scheduling import assign_organization_tasks
from ops.temperatures import ensure_cold_spots
from organizations.models import Organization, OrganizationSettings, unique_organization_slug


def create_location(company, name, industry, address):
    """Nova lokacija postojeće firme. Vlasnik firme već važi za nju."""
    if company is not None and getattr(company, 'is_archived', False):
        raise ValidationError('Arhivirana firma ne može da dobije nove lokacije.')
    location = Organization(
        company=company,
        name=name,
        address=address,
        industry=industry,
        slug=unique_organization_slug(name),
        tasks_started_on=timezone.localdate(),
    )
    location.full_clean()
    location.save()
    OrganizationSettings.objects.get_or_create(organization=location)
    assign_organization_tasks(location)
    ensure_cold_spots(location)
    return location
