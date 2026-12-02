"""Idle accounts: IDLE_PAUSE_DAYS without a visit stops their syncs, IDLE_DELETE_DAYS deletes
them (`manage.py cleanup_accounts`). 0 turns either off."""

from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone


def pause_cutoff(now: datetime | None = None) -> datetime | None:
    """Accounts last seen before this are not synced; None when pausing is off."""
    if not settings.IDLE_PAUSE_DAYS:
        return None
    return (now or timezone.now()) - timedelta(days=settings.IDLE_PAUSE_DAYS)


def delete_cutoff(now: datetime | None = None) -> datetime | None:
    if not settings.IDLE_DELETE_DAYS:
        return None
    return (now or timezone.now()) - timedelta(days=settings.IDLE_DELETE_DAYS)


def is_idle(last_seen: datetime, now: datetime | None = None) -> bool:
    cutoff = pause_cutoff(now)
    return cutoff is not None and last_seen < cutoff
