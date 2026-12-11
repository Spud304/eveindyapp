"""Idle accounts: last seen tracking, paused syncs, the daily cleanup."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from apps.accounts import services, sso
from apps.accounts.models import User
from apps.accounts.sso import SsoIdentity
from apps.esidata import sync, tasks
from apps.esidata.models import CharacterRoles, Feed

from .conftest import CORP, MAIN

pytestmark = pytest.mark.django_db
OTHER = 90000005


def ago(days=0, hours=0):
    return timezone.now() - timedelta(days=days, hours=hours)


def set_seen(u, when):
    User.objects.filter(pk=u.pk).update(last_seen_at=when)
    u.refresh_from_db()


@pytest.fixture
def queued(monkeypatch):
    seen = []
    monkeypatch.setattr(tasks, "enqueue_account_sync", lambda uid: seen.append(uid) or True)
    return seen


def visit(u):
    c = Client()
    c.force_login(u)
    c.get("/api/me")


def test_a_visit_is_recorded_at_most_once_an_hour(user, queued):
    set_seen(user, ago(hours=2))
    visit(user)
    user.refresh_from_db()
    first = user.last_seen_at
    assert timezone.now() - first < timedelta(minutes=1)
    set_seen(user, ago(hours=0.5))
    visit(user)
    user.refresh_from_db()
    assert user.last_seen_at < first  # within the hour: not written again
    assert queued == []  # pausing is off: nothing to resume


def test_coming_back_after_going_idle_queues_a_sync(user, queued, settings):
    settings.IDLE_PAUSE_DAYS = 30
    set_seen(user, ago(days=10))
    visit(user)
    assert queued == []
    set_seen(user, ago(days=31))
    visit(user)
    assert queued == [user.pk]


def other_account(roles=("Director",)):
    ch = services.upsert_character(SsoIdentity(OTHER, "Other", "x", ()), {"corporation_id": CORP})
    u = services.ensure_user(ch)
    services.store_tokens(
        ch, {"access_token": "a", "refresh_token": "r"}, tuple(sync.SCOPE.values())
    )
    CharacterRoles.objects.create(character_id=OTHER, corporation_id=CORP, roles=list(roles))
    return u


def test_idle_accounts_are_not_synced_and_their_tokens_not_used(user, settings, monkeypatch):
    settings.IDLE_PAUSE_DAYS = 30
    idle = other_account()  # the only Director with every scope
    set_seen(idle, ago(days=40))
    used = []
    monkeypatch.setattr(sync, "refresh_affiliations", lambda chars, client: None)
    monkeypatch.setattr(
        sync, "sync_character", lambda ch, feeds=None, client=None: used.append(ch.pk) or []
    )
    monkeypatch.setattr(sync, "_ensure_corporation", lambda corp_id, client: None)
    sources = []

    def record(kind, owner_id, feed, fetch, source=None):
        sources.append((feed, source.pk if source else None))
        return None

    monkeypatch.setattr(sync, "_record", record)
    users, _ = sync.sync_all(client=object())
    assert [u.pk for u in users] == [user.pk] and used == [MAIN]
    # MAIN's token lacks the corp scopes, and the idle Director's is not used instead.
    assert all(source is None for _, source in sources)
    settings.IDLE_PAUSE_DAYS = 0
    sources.clear()
    users, _ = sync.sync_all(client=object())
    assert len(users) == 2 and (Feed.ASSETS, OTHER) in sources


def test_cleanup_is_off_by_default(user, capsys):
    set_seen(user, ago(days=1000))
    call_command("cleanup_accounts")
    assert "are off" in capsys.readouterr().out
    assert User.objects.filter(pk=user.pk).exists()


def test_cleanup_deletes_long_idle_accounts_but_not_staff(user, settings, monkeypatch, capsys):
    monkeypatch.setattr(sso, "revoke_refresh_token", lambda token: True)
    settings.IDLE_PAUSE_DAYS, settings.IDLE_DELETE_DAYS = 30, 180
    gone = other_account()
    set_seen(gone, ago(days=200))
    set_seen(user, ago(days=200))
    User.objects.filter(pk=user.pk).update(is_staff=True)
    call_command("cleanup_accounts", "--dry-run")
    assert "would delete account" in capsys.readouterr().out
    assert User.objects.filter(pk=gone.pk).exists()
    call_command("cleanup_accounts")
    out = capsys.readouterr().out
    assert "2 accounts idle" in out and f"deleted account {gone.pk}" in out
    assert not User.objects.filter(pk=gone.pk).exists()
    assert User.objects.filter(pk=user.pk).exists()  # staff stays
