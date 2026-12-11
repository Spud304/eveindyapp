"""Moving an account's planning data between instances (export_account / import_account)."""

import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.accounts import services
from apps.accounts.sso import SsoIdentity
from apps.esidata.models import IndustryJob
from apps.planning.models import BuildRules, JobLink, Plan, PlanLine, Station
from apps.planning.transfer import ImportRefused, export_account, import_account

from .conftest import AZBEL_ID, NPC, job

pytestmark = pytest.mark.django_db


@pytest.fixture
def source(user):
    BuildRules.objects.create(user=user, item_blacklist=[34], buy_categories=["t2_components"])
    azbel = Station.objects.create(
        user=user,
        name="Azbel",
        location_id=AZBEL_ID,
        system_id=1,
        rig_type_ids=[37146],
        activities=["manufacturing"],
        facility_tax=1.5,
        tax_confirmed=True,
        source="manual",
    )
    Station.objects.create(
        user=user, name="Jita 4-4", location_id=NPC, system_id=2, source="discovered"
    )
    active = Plan.objects.create(
        user=user,
        name="dreadbatch",
        is_active=True,
        activated_at=timezone.now(),
        station_ids=[azbel.pk],
        reserve_assets=True,
        priority=10,
        visibility="link",
        share_token="tok",
        category_overrides={"t2_components": "build"},
        choices={"691": {"me": 10}},
    )
    PlanLine.objects.create(
        plan=active, type_id=587, quantity=3, position=0, blueprint_item_ids=[55]
    )
    done = Plan.objects.create(user=user, name="old", completed_at=timezone.now())
    PlanLine.objects.create(plan=done, type_id=588, quantity=1)
    JobLink.objects.create(user=user, plan=active, job=job(1, AZBEL_ID), source="auto")
    JobLink.objects.create(user=user, plan=None, job=job(2, AZBEL_ID), source="manual")
    return user


def other_account():
    ch = services.upsert_character(SsoIdentity(90000050, "Hosted", "h", ()), {})
    return services.ensure_user(ch)


def test_round_trip_keeps_everything_and_remaps_stations(source):
    data = json.loads(json.dumps(export_account(source)))  # as written to a file
    IndustryJob.objects.filter(pk=1).delete()  # the new instance never saw this old job
    target = other_account()
    counts = import_account(target, data)
    assert counts == {"stations": 2, "plans": 2, "lines": 2, "job_links": 2, "jobs_added": 1}

    rules = BuildRules.objects.get(user=target)
    assert rules.item_blacklist == [34] and rules.buy_categories == ["t2_components"]
    azbel = Station.objects.get(user=target, name="Azbel")
    assert (azbel.rig_type_ids, azbel.facility_tax, azbel.tax_confirmed) == ([37146], 1.5, True)

    plan = Plan.objects.get(user=target, name="dreadbatch")
    assert plan.station_ids == [azbel.pk]  # this database's station, not the old id
    assert plan.is_active and plan.activated_at is not None and plan.reserve_assets
    assert plan.choices == {"691": {"me": 10}} and plan.category_overrides == {
        "t2_components": "build"
    }
    assert plan.visibility == "link" and plan.share_token not in (None, "tok")  # a new link
    line = plan.lines.get()
    assert (line.type_id, line.quantity, line.blueprint_item_ids) == (587, 3, [55])
    assert Plan.objects.get(user=target, name="old").completed_at is not None

    links = {link.job_id: link for link in JobLink.objects.filter(user=target)}
    assert links[1].plan == plan and links[1].source == "auto"
    assert links[2].plan is None and links[2].source == "manual"
    restored = IndustryJob.objects.get(pk=1)
    assert restored.blueprint_type_id == 691 and restored.status == "active"


def test_a_job_the_instance_already_has_is_not_overwritten(source):
    data = export_account(source)
    IndustryJob.objects.filter(pk=1).update(status="delivered")  # synced here since
    Plan.objects.filter(user=source).delete()
    Station.objects.filter(user=source).delete()
    import_account(source, data)
    assert IndustryJob.objects.get(pk=1).status == "delivered"


def test_import_needs_an_empty_account_and_a_known_version(source):
    data = export_account(source)
    with pytest.raises(ImportRefused, match="already has plans"):
        import_account(source, data)
    with pytest.raises(ImportRefused, match="version"):
        import_account(other_account(), {**data, "version": 99})


def test_commands_write_and_read_a_file(source, tmp_path, capsys):
    call_command("export_account", str(source.pk))
    path = tmp_path / "export.json"
    path.write_text(capsys.readouterr().out, encoding="utf-8")
    target = other_account()
    call_command("import_account", str(target.pk), str(path))
    assert "imported into account" in capsys.readouterr().out
    assert Plan.objects.filter(user=target).count() == 2
    with pytest.raises(CommandError):
        call_command("import_account", str(target.pk), str(path))
