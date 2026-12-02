"""Header mode: behind EVE Gateway, who is signed in comes from its X-Gateway-* headers
(TRUSTED_IDENTITY_HEADER). The gateway's Caddy strips client-sent ones, so a header that
arrives came from the gateway. One account per gateway Member (`User.gateway_member_id`).

- Gated paths always carry the headers (a request without them never reaches the app). A
  missing or different Member id there ends the session.
- Public paths carry them only for a signed-in Member with the Indy grant. Without them the
  request is anonymous, and the session is kept for later.
- A Member's first request adopts the account that holds their main character, but only if
  the owner hash still matches; a changed hash is a sold character and gets a new account.
"""

import logging

from django.conf import settings
from django.contrib import auth
from django.contrib.auth.models import AnonymousUser
from django.db import transaction
from django.http import HttpRequest, HttpResponse

from . import services
from .models import User
from .sso import SsoIdentity

log = logging.getLogger(__name__)
BACKEND = "django.contrib.auth.backends.ModelBackend"

MEMBER_ID = "HTTP_X_GATEWAY_MEMBER_ID"
MAIN_ID = "HTTP_X_GATEWAY_MAIN_CHARACTER_ID"
MAIN_NAME = "HTTP_X_GATEWAY_MAIN_CHARACTER_NAME"
OWNER_HASH = "HTTP_X_GATEWAY_MAIN_OWNER_HASH"

PUBLIC_PREFIXES = ("/shared/", "/api/shared/")
PUBLIC_PATHS = frozenset({"/api/me", "/api/health"})


class GatewayError(Exception):
    status = 400


class MemberConflict(GatewayError):
    status = 409


def logout_url() -> str:
    """The gateway's sign-out page: a GET asks "Sign out of the Gateway and every App?"."""
    return f"{settings.GATEWAY_URL}/auth/logout" if settings.GATEWAY_URL else "/"


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def account_for(member_id: str, main_id: str, name: str, owner_hash: str) -> User:
    """The Member's account: found by Member id, else adopted or created from the main."""
    user = User.objects.filter(gateway_member_id=member_id).first()
    if user is not None:
        return user
    if not main_id.isdigit() or not owner_hash:
        raise GatewayError("the gateway sent no main character id or owner hash")
    character_id = int(main_id)
    affiliation = services.fetch_affiliation(character_id)
    identity = SsoIdentity(character_id, name, owner_hash, ())
    with transaction.atomic():
        # A different stored owner hash detaches the character (a transfer), so it is adopted
        # only by the EVE account that still owns it.
        character = services.upsert_character(identity, affiliation)
        account = character.user
        if account is not None and account.gateway_member_id not in (None, member_id):
            raise MemberConflict(
                f"{character.name} belongs to an Indy account of another gateway Member; "
                "an admin has to sort it out"
            )
        if account is None:
            account = services.ensure_user(character)
        account.gateway_member_id = member_id
        account.save(update_fields=["gateway_member_id"])
    log.info("gateway Member %s signed in as account %s", member_id, account.pk)
    return account


class GatewayIdentityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest):
        if settings.TRUSTED_IDENTITY_HEADER:
            refused = self._identify(request)
            if refused is not None:
                return refused
        return self.get_response(request)

    def _identify(self, request: HttpRequest) -> HttpResponse | None:
        member_id = request.META.get(MEMBER_ID, "").strip()
        current = request.user
        if not member_id:
            if is_public(request.path):
                request.user = AnonymousUser()  # the session stays for the Member's next visit
            elif current.is_authenticated:
                auth.logout(request)
            return None
        if current.is_authenticated and getattr(current, "gateway_member_id", None) == member_id:
            return None
        try:
            account = account_for(
                member_id,
                request.META.get(MAIN_ID, "").strip(),
                request.META.get(MAIN_NAME, "").strip(),
                request.META.get(OWNER_HASH, "").strip(),
            )
        except GatewayError as exc:
            log.warning("gateway sign-in refused for Member %s: %s", member_id, exc)
            return HttpResponse(f"Indy App: {exc}", status=exc.status, content_type="text/plain")
        if current.is_authenticated:
            auth.logout(request)
        auth.login(request, account, backend=BACKEND)
        return None
