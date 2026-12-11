"""Who may sign in with EVE SSO on this copy (SIGNUP_ALLOW). Checked at every login, so a
character that left an allowed corp is refused at its next one. Linking a character to an
account you are signed in to is not gated."""

from django.conf import settings

from .models import EveCharacter, User


def refusal(character: EveCharacter) -> str | None:
    """Why this character may not sign in, or None when it may."""
    rules = set(settings.SIGNUP_ALLOW)
    if not rules:
        # Only the first account: its characters log in, nobody new signs up. Accounts
        # without characters (a createsuperuser admin) do not count as the first.
        if (
            character.user_id is not None
            or not User.objects.filter(characters__isnull=False).exists()
        ):
            return None
        return "this copy is for its owner only; ask them to add you to SIGNUP_ALLOW"
    if "*" in rules:
        return None
    mine = {f"character:{character.character_id}"}
    if character.corporation_id:
        mine.add(f"corporation:{character.corporation_id}")
    if character.alliance_id:
        mine.add(f"alliance:{character.alliance_id}")
    if mine & rules:
        return None
    return f"{character.name} is not allowed to sign in here (SIGNUP_ALLOW)"
