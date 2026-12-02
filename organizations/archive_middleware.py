"""B8B/B8B.1: blokiraj operativne POST na arhiviranom ili još neaktivnom tenant-u."""

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import resolve, reverse

from organizations.archiving import is_organization_operational, operations_effective_from


# POST action-i dozvoljeni i van operativnog režima (lifecycle / navigacija).
_ALLOWED_ACTIONS = frozenset({
    'enter_location',
    'archive_location',
    'reactivate_location',
    'archive_organization',
    'reactivate_organization',
    'archive_company',
    'reactivate_company',
})

_ALLOWED_URL_NAMES = frozenset({
    'leave_location_work',
    'logout',
    'login',
    'switch_location',
})


class ArchiveReadOnlyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method == 'POST':
            org = getattr(request, 'tenant', None)
            if org is not None and not is_organization_operational(org):
                action = (request.POST.get('action') or '').strip()
                try:
                    match = resolve(request.path_info)
                    url_name = match.url_name or ''
                except Exception:
                    url_name = ''
                if action not in _ALLOWED_ACTIONS and url_name not in _ALLOWED_URL_NAMES:
                    if getattr(org, 'is_archived', False):
                        msg = 'Objekat je arhiviran — dozvoljen je samo pregled istorije.'
                    else:
                        effective = operations_effective_from(org)
                        msg = (
                            f'Operativni rad počinje {effective.isoformat()}.'
                            if effective
                            else 'Objekat još nije u operativnom režimu.'
                        )
                    messages.error(request, msg)
                    referer = request.META.get('HTTP_REFERER')
                    if referer:
                        return redirect(referer)
                    return redirect(reverse('today'))
        return self.get_response(request)
