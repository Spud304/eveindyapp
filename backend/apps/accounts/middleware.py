import logging
from datetime import timedelta

from django.utils import timezone

from .models import User

log = logging.getLogger(__name__)
SEEN_RESOLUTION = timedelta(hours=1)


class LastSeenMiddleware:
    """Record when an account was last used, at most once an hour. A visit after the account
    went idle queues a sync, since scheduled syncs skipped it meanwhile."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            seen(user)
        return self.get_response(request)


def seen(user: User) -> None:
    now = timezone.now()
    last = user.last_seen_at
    if last is not None and now - last < SEEN_RESOLUTION:
        return
    User.objects.filter(pk=user.pk).update(last_seen_at=now)
    user.last_seen_at = now
    from apps.esidata.idle import is_idle

    if last is not None and is_idle(last, now):
        from apps.esidata.tasks import enqueue_account_sync

        try:
            enqueue_account_sync(user.pk)
        except Exception:  # a broker outage must not fail the request; cron resumes it
            log.exception("could not queue a sync for returning account %s", user.pk)
