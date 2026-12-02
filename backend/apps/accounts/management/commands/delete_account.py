from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.accounts import deletion
from apps.accounts.models import User


class Command(BaseCommand):
    help = (
        "Delete an account: its plans, stations, characters, their data and ESI tokens (revoked "
        "at EVE SSO), and corp data no other account may read. Shows what it would delete "
        "unless --yes."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("user_id", type=int)
        parser.add_argument("--yes", action="store_true", help="delete; cannot be undone")

    def handle(self, *args, **o) -> None:
        user = User.objects.filter(pk=o["user_id"]).first()
        if user is None:
            raise CommandError("no such account")
        names = ", ".join(user.characters.order_by("name").values_list("name", flat=True))
        self.stdout.write(
            f"account {user.pk} ({user}): {user.plans.count()} plans, "
            f"{user.stations.count()} stations, characters: {names or 'none'}"
        )
        if not o["yes"]:
            self.stdout.write("nothing deleted; run again with --yes to delete it")
            return
        out = deletion.delete_account(user)
        self.stdout.write(
            f"deleted {out.account}: {len(out.characters)} characters, {out.plans} plans; "
            f"corp feeds dropped: {out.corp_feeds_dropped or 'none'}"
        )
