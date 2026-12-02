"""H4: vreme pojavljivanja zadatka (appear_time / appear_at).

Zajednički Task Engine mehanizam. Aktivno za custom + t2w/t2m.
t1/t2/t3 i event zadržavaju dosadašnje ponašanje (appear_at ostaje null).
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.utils import timezone

from ops.hygiene_periodic import PERIODIC_HYGIENE_CODES
from ops.scheduling import BELGRADE


def supports_appear_schedule(definition) -> bool:
    if definition is None:
        return False
    if getattr(definition, 'organization_id', None) is not None:
        return True
    return definition.code in PERIODIC_HYGIENE_CODES


def occurrence_has_appeared(occurrence, *, when=None) -> bool:
    """True ako je zadatak operativno dostupan po appear_at (ili nema ograničenja)."""
    if occurrence is None:
        return False
    if occurrence.appear_at is None:
        return True
    moment = when or timezone.now()
    return occurrence.appear_at <= moment


def assert_occurrence_appeared(occurrence, *, when=None):
    if occurrence_has_appeared(occurrence, when=when):
        return
    local = timezone.localtime(occurrence.appear_at, BELGRADE)
    raise ValidationError(
        f'Zadatak još nije dostupan. Pojavljuje se {local.strftime("%d.%m.%Y. %H:%M")}.'
    )


def period_active_calendar(occurrence, today=None) -> bool:
    if occurrence is None:
        return False
    day = today
    if day is None:
        day = timezone.localtime(timezone.now(), BELGRADE).date()
    return occurrence.period_start <= day <= occurrence.period_end


def occurrence_operable(occurrence, *, today=None, when=None) -> bool:
    """U periodu, pojavio se, OPEN — spreman za rad zaposlenog."""
    if occurrence is None:
        return False
    if occurrence.status != occurrence.Status.OPEN:
        return False
    if not period_active_calendar(occurrence, today=today):
        return False
    return occurrence_has_appeared(occurrence, when=when)
