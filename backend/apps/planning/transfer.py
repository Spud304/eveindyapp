"""Move one account's planning data to another instance (`export_account` / `import_account`).

Carried: build rules, stations, plans with their lines, and job links with the industry jobs
they point at (ESI drops completed jobs after a while, so a new instance could not fetch them
again and plan progress would be lost). Not carried: characters, tokens and other ESI data;
the characters are linked again on the new instance and sync from there.

Game ids (types, locations, item ids, job ids) are the same everywhere. Station ids are this
database's own, so plans' `station_ids` are remapped. Link-shared plans get a new share token:
the old links point at the old site.
"""

from datetime import datetime

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.accounts.models import User
from apps.esidata.models import IndustryJob

from .models import BuildRules, JobLink, Plan, PlanLine, Station
from .sharing import new_token

VERSION = 1
SKIP = {"id", "user", "plan", "created_at", "updated_at"}


def _fields(obj, skip=SKIP) -> dict:
    out = {}
    for f in obj._meta.concrete_fields:
        if f.name in skip:
            continue
        value = getattr(obj, f.attname)
        out[f.name] = value.isoformat() if isinstance(value, datetime) else value
    return out


def _model_kwargs(model, data: dict) -> dict:
    """Known fields only, datetimes parsed back."""
    out = {}
    for f in model._meta.concrete_fields:
        if f.name in SKIP or f.name not in data:
            continue
        value = data[f.name]
        if value is not None and f.get_internal_type() == "DateTimeField":
            value = parse_datetime(value)
        out[f.attname] = value
    return out


def export_account(user: User) -> dict:
    rules = BuildRules.objects.filter(user=user).first()
    plans = list(user.plans.prefetch_related("lines"))
    links = list(JobLink.objects.filter(user=user).select_related("job"))
    return {
        "version": VERSION,
        "exported_at": timezone.now().isoformat(),
        "account": user.display_name,
        "build_rules": _fields(rules) if rules else None,
        "stations": [{"id": s.pk, **_fields(s)} for s in user.stations.all()],
        "plans": [
            {"id": p.pk, **_fields(p), "lines": [_fields(line) for line in p.lines.all()]}
            for p in plans
        ],
        "job_links": [
            {
                "plan": link.plan_id,
                "source": link.source,
                "job": {"job_id": link.job_id, **_fields(link.job, SKIP | {"job_id"})},
            }
            for link in links
        ],
    }


class ImportRefused(Exception):
    pass


def import_account(user: User, data: dict) -> dict:
    """Add an export to an account that has no plans or stations yet. Returns counts."""
    if data.get("version") != VERSION:
        raise ImportRefused(f"export version {data.get('version')}, expected {VERSION}")
    if user.plans.exists() or user.stations.exists():
        raise ImportRefused(
            f"account {user.pk} already has plans or stations; import into an empty one"
        )
    counts = {"stations": 0, "plans": 0, "lines": 0, "job_links": 0, "jobs_added": 0}
    with transaction.atomic():
        if data.get("build_rules"):
            BuildRules.objects.update_or_create(
                user=user, defaults=_model_kwargs(BuildRules, data["build_rules"])
            )
        station_ids = {}
        for s in data["stations"]:
            station_ids[s["id"]] = Station.objects.create(user=user, **_model_kwargs(Station, s)).pk
            counts["stations"] += 1
        plan_ids = {}
        for p in data["plans"]:
            kwargs = _model_kwargs(Plan, p)
            kwargs["station_ids"] = [
                station_ids[i] for i in p.get("station_ids", []) if i in station_ids
            ]
            # Old share links point at the old site; a link-shared plan gets a new one here.
            if kwargs.get("share_token"):
                kwargs["share_token"] = new_token()
            plan = Plan.objects.create(user=user, **kwargs)
            plan_ids[p["id"]] = plan.pk
            counts["plans"] += 1
            for line in p["lines"]:
                PlanLine.objects.create(plan=plan, **_model_kwargs(PlanLine, line))
                counts["lines"] += 1
        for link in data["job_links"]:
            job = link["job"]
            # A job this instance already synced is newer than the exported copy; keep it.
            _, created = IndustryJob.objects.get_or_create(
                job_id=job["job_id"], defaults=_model_kwargs(IndustryJob, job)
            )
            counts["jobs_added"] += created
            JobLink.objects.update_or_create(
                user=user,
                job_id=job["job_id"],
                defaults={
                    "plan_id": plan_ids.get(link["plan"]) if link["plan"] is not None else None,
                    "source": link["source"],
                },
            )
            counts["job_links"] += 1
    return counts
