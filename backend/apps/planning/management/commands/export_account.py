import json

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.accounts.models import User
from apps.planning.transfer import export_account


class Command(BaseCommand):
    help = "Write one account's build rules, stations, plans and job links as JSON (to stdout)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("user_id", type=int)

    def handle(self, *args, **o) -> None:
        user = User.objects.filter(pk=o["user_id"]).first()
        if user is None:
            raise CommandError("no such account")
        self.stdout.write(json.dumps(export_account(user), indent=1))
