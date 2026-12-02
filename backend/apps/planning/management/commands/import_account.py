import json
import sys

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.accounts.models import User
from apps.planning.transfer import ImportRefused, import_account


class Command(BaseCommand):
    help = (
        "Add an export_account file (or stdin with -) to an account that has no plans or "
        "stations yet. Link the characters on this instance afterwards; their data syncs here."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("user_id", type=int)
        parser.add_argument("path", help="the export file, or - for stdin")

    def handle(self, *args, **o) -> None:
        user = User.objects.filter(pk=o["user_id"]).first()
        if user is None:
            raise CommandError("no such account")
        if o["path"] == "-":
            data = json.load(sys.stdin)
        else:
            with open(o["path"], encoding="utf-8") as f:
                data = json.load(f)
        try:
            counts = import_account(user, data)
        except ImportRefused as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"imported into account {user.pk} ({user}): {counts}")
