"""Many accounts on one instance: what one account may see of another's data when their
characters share a corp. MAIN (Director, the `user` fixture) and a second account whose
character is only a Factory_Manager in the same corp."""

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts import services
from apps.accounts.sso import SsoIdentity
from apps.esidata.access import other_readers
from apps.esidata.models import (
    BlueprintItem,
    CharacterRoles,
    CorpDivision,
    Corporation,
    Feed,
    FeedStatus,
    IndustryJob,
)
from apps.esidata.overview_api import divisions
from apps.planning import inputs, sharing, tracker
from apps.planning.models import JobLink, Plan, PlanLine, Visibility

from .conftest import AZBEL_ID, CORP, MAIN

pytestmark = pytest.mark.django_db
MATE, OUTSIDER, OTHER_CORP = 90000077, 90000088, 98000002
RIFTER, RIFTER_BP = 587, 691


def account(character_id, name, corp, roles):
    ch = services.upsert_character(
        SsoIdentity(character_id, name, f"o{character_id}", ()), {"corporation_id": corp}
    )
    u = services.ensure_user(ch)
    services.store_tokens(ch, {"access_token": "a", "refresh_token": "r"}, ("publicData",))
    CharacterRoles.objects.create(character_id=character_id, corporation_id=corp, roles=roles)
    return u


@pytest.fixture
def mate(user):
    Corporation.objects.create(id=CORP, name="Test Corp")
    return account(MATE, "Mate", CORP, ["Factory_Manager"])


def logged_in(u):
    c = Client()
    c.force_login(u)
    return c


def corp_job(job_id, installer, activity=1, licensed_runs=None, blueprint_id=1):
    now = timezone.now()
    return IndustryJob.objects.create(
        job_id=job_id,
        owner_kind="corporation",
        owner_id=CORP,
        installer_id=installer,
        facility_id=AZBEL_ID,
        location_id=AZBEL_ID,
        activity_id=activity,
        blueprint_id=blueprint_id,
        blueprint_type_id=RIFTER_BP,
        blueprint_location_id=AZBEL_ID,
        output_location_id=AZBEL_ID,
        product_type_id=RIFTER if activity == 1 else None,
        runs=1,
        licensed_runs=licensed_runs,
        status="active",
        duration=3600,
        start_date=now - timedelta(hours=1),
        end_date=now + timedelta(hours=1),
        last_seen_at=now,
    )


def corp_bpo(item_id):
    return BlueprintItem.objects.create(
        owner_kind="corporation",
        owner_id=CORP,
        item_id=item_id,
        type_id=RIFTER_BP,
        location_id=AZBEL_ID,
        location_flag="CorpSAG1",
        quantity=-1,
        runs=-1,
        material_efficiency=10,
        time_efficiency=20,
        root_location_id=AZBEL_ID,
        hangar_flag="CorpSAG1",
    )


def test_copies_in_the_making_read_the_original_only_with_the_blueprints_role(user, mate):
    corp_bpo(555)
    corp_job(1, installer=MAIN, activity=5, licensed_runs=10, blueprint_id=555)
    ((director_copy, _),) = inputs.incoming_copies(user)
    ((mate_copy, _),) = inputs.incoming_copies(mate)  # corp jobs: yes; corp blueprints: no
    assert (director_copy.me, director_copy.te) == (10, 20)
    assert (mate_copy.me, mate_copy.te) == (0, 0)


def test_sync_status_shows_only_readable_corp_feeds_without_other_accounts_names(user, mate):
    now = timezone.now()
    for feed in (Feed.ASSETS, Feed.JOBS):
        FeedStatus.objects.create(
            owner_kind="corporation",
            owner_id=CORP,
            feed=feed,
            source_character_id=MAIN,
            ok=False,
            error="character 90000001 token was rejected (invalid_grant); link it again",
            attempted_at=now,
        )
    rows = logged_in(mate).get("/api/sync/status").json()["feeds"]
    corp_rows = [r for r in rows if r["owner_kind"] == "corporation"]
    assert [r["feed"] for r in corp_rows] == ["jobs"]  # assets need Director
    assert corp_rows[0]["source_name"] == "another account"
    assert corp_rows[0]["source_character_id"] is None
    assert corp_rows[0]["error"] == "last sync failed"
    # The account whose character failed sees its own error.
    own = [
        r for r in logged_in(user).get("/api/sync/status").json()["feeds"] if r["feed"] == "jobs"
    ]
    assert "invalid_grant" in own[0]["error"] and own[0]["source_name"] == "Main"


def test_plan_header_problems_hide_other_accounts_token_errors(user, mate):
    from apps.esidata.freshness import feed_health

    FeedStatus.objects.create(
        owner_kind="corporation",
        owner_id=CORP,
        feed=Feed.JOBS,
        source_character_id=MAIN,
        ok=False,
        error="character 90000001 token was rejected (invalid_grant)",
        attempted_at=timezone.now(),
    )
    (corp,) = [h for h in feed_health(mate) if h.owner_kind == "corporation"]
    assert corp.error == "last sync failed"


def test_division_names_need_the_divisions_role(user, mate):
    CorpDivision.objects.create(corporation_id=CORP, division=1, name="Secret Projects")
    assert divisions(user) == {(CORP, "CorpSAG1"): "Secret Projects"}
    assert divisions(mate) == {}


def test_dashboard_says_which_corp_data_is_missing_without_stored_errors(user, mate):
    FeedStatus.objects.create(
        owner_kind="corporation",
        owner_id=CORP,
        feed=Feed.ASSETS,
        source_character_id=MAIN,
        ok=False,
        error="character 90000001 token was rejected (invalid_grant)",
        attempted_at=timezone.now(),
    )
    problems = [p["text"] for p in logged_in(mate).get("/api/dashboard").json()["problems"]]
    corp = [p for p in problems if p.startswith("Test Corp:")]
    assert corp == [
        "Test Corp: no corp assets, blueprints or hangar divisions. None of your characters "
        "with ESI access has the Director role there."
    ]
    assert not any("invalid_grant" in p or "90000001" in p for p in problems)


def test_corpmates_jobs_are_not_matched_to_your_plan(sde, user, mate):
    p = Plan.objects.create(
        user=user, name="P", is_active=True, activated_at=timezone.now() - timedelta(hours=2)
    )
    PlanLine.objects.create(plan=p, type_id=RIFTER, quantity=3)
    corp_job(1, installer=MAIN)
    corp_job(2, installer=MATE)
    tracker.match(user)
    assert list(JobLink.objects.filter(plan=p).values_list("job_id", flat=True)) == [1]


def test_corp_share_ends_when_the_owner_leaves_the_corp(user, mate):
    p = Plan.objects.create(user=user, name="Shared", visibility=Visibility.CORP)
    assert sharing.can_view(mate, p)
    assert [x.pk for x in sharing.corp_plans(mate)] == [p.pk]
    user.main_character.corporation_id = OTHER_CORP
    user.main_character.save()
    Plan.objects.filter(pk=p.pk).update(share_corporation_id=CORP)  # set while still in it
    p.refresh_from_db()
    assert not sharing.can_view(mate, p)
    assert sharing.corp_plans(mate) == []


def test_other_accounts_reading_the_same_corp_hangars_are_counted(user, mate):
    assert other_readers(user, Feed.ASSETS) == {}  # the mate cannot read corp assets
    account(OUTSIDER, "Second Director", CORP, ["Director"])
    assert other_readers(user, Feed.ASSETS) == {CORP: 1}
    assert other_readers(mate, Feed.ASSETS) == {}  # cannot read them itself
    account(90000099, "Elsewhere", OTHER_CORP, ["Director"])
    assert other_readers(user, Feed.ASSETS) == {CORP: 1}
