"""Account deletion, and the cleanup when a character is unlinked or transferred."""

import pytest
from django.core.management import call_command
from django.test import Client

from apps.accounts import deletion, services, sso
from apps.accounts.models import EsiToken, EveCharacter, User
from apps.accounts.sso import SsoIdentity
from apps.esidata.models import (
    Asset,
    BlueprintItem,
    CharacterRoles,
    CharacterSkill,
    CorpDivision,
    Corporation,
    FeedStatus,
    IndustryJob,
)
from apps.planning.models import JobLink, Plan, Station

from .conftest import CORP, MAIN, NPC, asset, job

pytestmark = pytest.mark.django_db
ALT, OTHER_DIRECTOR = 90000002, 90000003


@pytest.fixture
def revoked(monkeypatch):
    seen = []
    monkeypatch.setattr(sso, "revoke_refresh_token", lambda token: seen.append(token) or True)
    return seen


@pytest.fixture
def data(user):
    """MAIN's personal and corp data, a plan with a linked corp job, and an alt."""
    Corporation.objects.create(id=CORP, name="Test Corp")
    CorpDivision.objects.create(corporation_id=CORP, division=1, name="Main")
    asset(1, 34, 100, NPC)
    asset(2, 34, 500, NPC, flag="CorpSAG1", kind="corporation", owner=CORP)
    CharacterSkill.objects.create(
        character_id=MAIN, skill_id=3380, active_level=5, trained_level=5, skillpoints=1
    )
    FeedStatus.objects.create(
        owner_kind="character",
        owner_id=MAIN,
        feed="assets",
        ok=True,
        attempted_at="2026-12-01T00:00Z",
    )
    FeedStatus.objects.create(
        owner_kind="corporation",
        owner_id=CORP,
        feed="assets",
        ok=True,
        attempted_at="2026-12-01T00:00Z",
    )
    personal_linked = job(10, NPC, owner_kind="character", owner=MAIN)
    job(11, NPC, owner_kind="character", owner=MAIN)  # not in any plan
    corp_linked = job(12, NPC)
    job(13, NPC)
    p = Plan.objects.create(user=user, name="P")
    Station.objects.create(user=user, name="Keep", location_id=NPC, system_id=1)
    JobLink.objects.create(user=user, plan=p, job=personal_linked, source="manual")
    JobLink.objects.create(user=user, plan=p, job=corp_linked, source="manual")
    alt = services.upsert_character(SsoIdentity(ALT, "Alt", "oa", ()), {"corporation_id": CORP})
    services.link_character(user, alt)
    services.store_tokens(alt, {"access_token": "a", "refresh_token": "alt-r"}, ("publicData",))
    return p


def other_director():
    ch = services.upsert_character(
        SsoIdentity(OTHER_DIRECTOR, "Other", "ox", ()), {"corporation_id": CORP}
    )
    u = services.ensure_user(ch)
    services.store_tokens(ch, {"access_token": "a", "refresh_token": "x"}, ("publicData",))
    CharacterRoles.objects.create(
        character_id=OTHER_DIRECTOR, corporation_id=CORP, roles=["Director"]
    )
    return u


def test_delete_account_removes_everything_it_owns(
    user, data, revoked, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        out = deletion.delete_account(user)
    assert sorted(out.characters) == ["Alt", "Main"] and out.plans == 1
    assert not User.objects.filter(pk=user.pk).exists()
    assert not EveCharacter.objects.filter(pk__in=[MAIN, ALT]).exists()
    assert not EsiToken.objects.exists() and not CharacterSkill.objects.exists()
    assert not Plan.objects.exists() and not Station.objects.exists()
    assert not JobLink.objects.exists()
    # No one else reads the corp, so its data goes too.
    assert not Asset.objects.exists() and not IndustryJob.objects.exists()
    assert not CorpDivision.objects.exists() and not FeedStatus.objects.exists()
    assert sorted(revoked) == ["alt-r", "r"]  # after the commit


def test_corp_data_stays_while_another_account_reads_it(user, data, revoked):
    other_director()
    out = deletion.delete_account(user)
    assert out.corp_feeds_dropped == []
    assert Asset.objects.filter(owner_kind="corporation").count() == 1
    assert set(IndustryJob.objects.values_list("job_id", flat=True)) == {12, 13}
    assert CorpDivision.objects.exists()
    assert FeedStatus.objects.filter(owner_kind="corporation").exists()
    assert not FeedStatus.objects.filter(owner_kind="character").exists()


def test_revocation_runs_only_after_the_deletion_commits(user, data, revoked):
    deletion.delete_account(user)  # test transaction never commits
    assert revoked == []


def test_unlinking_drops_the_characters_data_but_keeps_plan_history(
    user, data, revoked, django_capture_on_commit_callbacks
):
    services.set_main_character(user, EveCharacter.objects.get(pk=ALT))
    other_director()  # so the corp keeps a reader
    with django_capture_on_commit_callbacks(execute=True):
        services.unlink_character(user, EveCharacter.objects.get(pk=MAIN))
    assert not EsiToken.objects.filter(character_id=MAIN).exists()
    assert not Asset.objects.filter(owner_kind="character", owner_id=MAIN).exists()
    assert not CharacterSkill.objects.filter(character_id=MAIN).exists()
    assert not CharacterRoles.objects.filter(character_id=MAIN).exists()
    assert not FeedStatus.objects.filter(owner_kind="character", owner_id=MAIN).exists()
    assert set(IndustryJob.objects.values_list("job_id", flat=True)) == {10, 12, 13}
    assert Asset.objects.filter(owner_kind="corporation").exists()
    assert revoked == ["r"]


def test_unlinking_the_last_reader_drops_the_corp_data(user, data, revoked):
    services.set_main_character(user, EveCharacter.objects.get(pk=ALT))
    services.unlink_character(user, EveCharacter.objects.get(pk=MAIN))
    assert not Asset.objects.filter(owner_kind="corporation").exists()
    assert set(IndustryJob.objects.values_list("job_id", flat=True)) == {10, 12}  # linked only


def test_a_transferred_character_loses_its_old_data(user, data):
    services.upsert_character(SsoIdentity(MAIN, "Main", "new-owner", ()), {"corporation_id": CORP})
    assert not Asset.objects.filter(owner_kind="character", owner_id=MAIN).exists()
    assert not CharacterSkill.objects.filter(character_id=MAIN).exists()
    assert set(
        IndustryJob.objects.filter(owner_kind="character").values_list("job_id", flat=True)
    ) == {10}


def test_delete_account_endpoint_needs_the_name_and_signs_out(user, data, revoked):
    c = Client()
    c.force_login(user)
    url = "/api/account/delete"
    assert c.post(url, {"confirm": "Mian"}, content_type="application/json").status_code == 400
    assert User.objects.filter(pk=user.pk).exists()
    assert c.post(url, {"confirm": "Main"}, content_type="application/json").status_code == 204
    assert not User.objects.filter(pk=user.pk).exists()
    assert c.get("/api/me").json()["authenticated"] is False


def test_delete_account_command_previews_without_yes(user, data, revoked, capsys):
    call_command("delete_account", str(user.pk))
    assert "nothing deleted" in capsys.readouterr().out
    assert User.objects.filter(pk=user.pk).exists()
    call_command("delete_account", str(user.pk), "--yes")
    assert not User.objects.filter(pk=user.pk).exists()


def test_blueprints_of_a_deleted_account_go_too(user, data, revoked):
    BlueprintItem.objects.create(
        owner_kind="character",
        owner_id=MAIN,
        item_id=5,
        type_id=691,
        location_id=NPC,
        location_flag="Hangar",
        quantity=-2,
        runs=3,
        material_efficiency=10,
        time_efficiency=20,
        root_location_id=NPC,
        hangar_flag="Hangar",
    )
    deletion.delete_account(user)
    assert not BlueprintItem.objects.exists()
