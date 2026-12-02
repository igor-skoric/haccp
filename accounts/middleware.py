from django.http import HttpResponseForbidden
from django.urls import resolve

from accounts.impersonation import VIEW_AS_SESSION_KEY, can_view_as
from accounts.models import User
from accounts.permissions import is_platform_admin

# Mutating HTTP methods blocked while view_as is active.
_UNSAFE_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})

# Safe exits / session end only — no evidence or config writes.
_VIEW_AS_ALLOWED_URL_NAMES = frozenset({
    'view_as_stop',
    'logout',
})


class ImpersonationMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.impersonator = None
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated and is_platform_admin(user):
            target_id = request.session.get(VIEW_AS_SESSION_KEY)
            if target_id:
                target = (
                    User.objects.filter(pk=target_id)
                    .select_related('organization')
                    .first()
                )
                if can_view_as(user, target):
                    request.impersonator = user
                    request.user = target
                else:
                    request.session.pop(VIEW_AS_SESSION_KEY, None)
        return self.get_response(request)


class ViewAsReadOnlyMiddleware:
    """view_as is preview-only; mutations require platform work mode."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            getattr(request, 'impersonator', None) is not None
            and request.method in _UNSAFE_METHODS
        ):
            try:
                url_name = resolve(request.path_info).url_name or ''
            except Exception:
                url_name = ''
            if url_name not in _VIEW_AS_ALLOWED_URL_NAMES:
                return HttpResponseForbidden(
                    'Pregled kao korisnik je samo za čitanje. '
                    'Za izmene koristi „Uđi u rad“ (work mode).'
                )
        return self.get_response(request)
