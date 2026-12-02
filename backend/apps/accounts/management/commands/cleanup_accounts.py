import logging

from django.core.management.base import BaseCommand, CommandParser

from apps.accounts import deletion
from apps.accounts.models import User
from apps.esidata.idle import delete_cutoff, pause_cutoff

log = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Delete accounts idle longer than IDLE_DELETE_DAYS (staff accounts are kept), and report "
        "how many are paused by IDLE_PAUSE_DAYS. Does nothing while both are 0 (the default)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="report, delete nothing")

    def handle(self, *args, **o) -> None:
        pause, delete = pause_cutoff(), delete_cutoff()
        if pause is None and delete is None:
            self.stdout.write("cleanup_accounts: IDLE_PAUSE_DAYS and IDLE_DELETE_DAYS are off")
            return
        if pause is not None:
            paused = User.objects.filter(last_seen_at__lt=pause).count()
            self.stdout.write(f"{paused} accounts idle since before {pause:%Y-%m-%d}: not synced")
        if delete is None:
            return
        doomed = User.objects.filter(last_seen_at__lt=delete, is_staff=False).order_by("pk")
        for user in doomed:
            pk, seen = user.pk, f"{user.last_seen_at:%Y-%m-%d}"
            if o["dry_run"]:
                self.stdout.write(f"would delete account {pk} ({user}), last seen {seen}")
                continue
            out = deletion.delete_account(user)
            log.info("deleted idle account %s (%s), last seen %s", pk, out.account, seen)
            self.stdout.write(
                f"deleted account {pk} ({out.account}), last seen {seen}: "
                f"{len(out.characters)} characters, {out.plans} plans"
            )
