"""Header mode: signing in from EVE Gateway's X-Gateway-* headers."""

import pytest
from django.test import Client

from apps.accounts import services
from apps.accounts.models import EsiToken, EveCharacter, User
from apps.accounts.sso import SsoIdentity

from .conftest import ALT_ID, MAIN_ID

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def header_mode(settings, monkeypatch):
    settings.TRUSTED_IDENTITY_HEADER = True
    settings.GATEWAY_URL = "https://eve.gateway.test"
    monkeypatch.setattr(services, "fetch_affiliation", lambda cid: {"corporation_id": 98000001})


def member(member_id="7", main=MAIN_ID, name="Spud", owner="owner-1"):
    return {
        "HTTP_X_GATEWAY_MEMBER_ID": member_id,
        "HTTP_X_GATEWAY_MAIN_CHARACTER_ID": str(main),
        "HTTP_X_GATEWAY_MAIN_CHARACTER_NAME": name,
        "HTTP_X_GATEWAY_MAIN_OWNER_HASH": owner,
    }


def me(client, **headers):
    return client.get("/api/me", **headers).json()


def existing_account(owner="owner-1"):
    ch = services.upsert_character(SsoIdentity(MAIN_ID, "Spud", owner, ()), {})
    user = services.ensure_user(ch)
    services.store_tokens(ch, {"access_token": "a", "refresh_token": "r"}, ("publicData",))
    return user


def test_headers_are_ignored_when_header_mode_is_off(client, settings):
    settings.TRUSTED_IDENTITY_HEADER = False
    assert me(client, **member())["authenticated"] is False
    assert not User.objects.exists()


def test_first_request_creates_one_account_per_member(client):
    first = me(client, **member())
    assert first["authenticated"] and first["display_name"] == "Spud"
    assert first["gateway_logout_url"] == "https://eve.gateway.test/auth/logout"
    user = User.objects.get()
    assert user.gateway_member_id == "7" and user.main_character_id == MAIN_ID
    assert client.get("/api/plans", **member()).status_code == 200
    assert User.objects.count() == 1


def test_an_existing_account_is_adopted_when_the_owner_hash_matches(client):
    user = existing_account()
    assert me(client, **member())["user_id"] == user.pk
    user.refresh_from_db()
    assert user.gateway_member_id == "7"
    assert EsiToken.objects.filter(character_id=MAIN_ID).exists()


def test_a_sold_main_gets_a_new_account_not_the_old_one(client):
    old = existing_account(owner="seller")
    got = me(client, **member(owner="buyer"))
    assert got["user_id"] != old.pk
    assert EveCharacter.objects.get(pk=MAIN_ID).user_id == got["user_id"]
    assert not EsiToken.objects.filter(character_id=MAIN_ID).exists()  # the seller's token
    old.refresh_from_db()
    assert old.gateway_member_id is None


def test_an_account_already_tied_to_another_member_is_refused(client):
    user = existing_account()
    User.objects.filter(pk=user.pk).update(gateway_member_id="99")
    resp = client.get("/api/plans", **member())
    assert resp.status_code == 409 and b"another gateway Member" in resp.content


def test_a_different_member_mid_session_switches_account(client):
    first = me(client, **member())["user_id"]
    second = me(client, **member("8", main=ALT_ID, name="Other", owner="o2"))["user_id"]
    assert first != second
    assert User.objects.get(pk=second).gateway_member_id == "8"


def test_no_header_on_a_gated_path_ends_the_session(client):
    me(client, **member())
    assert client.get("/api/plans").status_code == 401
    assert "_auth_user_id" not in client.session


def test_no_header_on_a_public_path_is_anonymous_but_keeps_the_session(client):
    me(client, **member())
    assert me(client)["authenticated"] is False
    assert "_auth_user_id" in client.session
    assert me(client, **member())["authenticated"] is True


def test_missing_main_or_owner_hash_is_refused(client):
    headers = member()
    del headers["HTTP_X_GATEWAY_MAIN_OWNER_HASH"]
    assert client.get("/api/plans", **headers).status_code == 400
    assert not User.objects.exists()


def test_login_only_links_characters_and_logout_goes_to_the_gateway(client, monkeypatch):
    from apps.accounts import sso

    monkeypatch.setattr(sso, "build_authorize_url", lambda **kw: "https://sso.test/authorize")
    resp = client.get("/auth/login", {"next": "/plans"}, **member())
    assert resp.status_code == 302 and resp["Location"] == "/plans"  # no SSO login
    resp = client.get("/auth/login", {"mode": "link"}, **member())
    assert resp["Location"] == "https://sso.test/authorize"
    resp = client.post("/auth/logout", **member())
    assert resp.status_code == 302 and resp["Location"] == "https://eve.gateway.test/auth/logout"


def test_header_mode_off_keeps_the_old_login_and_logout(client, settings, monkeypatch):
    from apps.accounts import sso

    settings.TRUSTED_IDENTITY_HEADER = False
    monkeypatch.setattr(sso, "build_authorize_url", lambda **kw: "https://sso.test/authorize")
    assert client.get("/auth/login")["Location"] == "https://sso.test/authorize"
    assert Client().post("/auth/logout")["Location"] == "/"
    assert me(client)["gateway_logout_url"] is None
