"""Removing what an account or a character leaves behind.

- A character that leaves an account (unlinked, or transferred to another EVE account) has its
  synced data dropped: snapshots, skills, roles, feed status. Its job history stays only where
  a plan links a job.
- Deleting an account removes its plans, stations and rules (they cascade), its characters
  with their data and tokens, and corp data no remaining account may read. Refresh tokens are
  revoked at EVE SSO after the deletion commits.
"""

import logging
from dataclasses import dataclass, field

from django.db import transaction

from . import crypto, sso
from .models import EsiToken, EveCharacter, User

log = logging.getLogger(__name__)


def forget_character(character_id: int) -> None:
    """Drop a character's synced data. Jobs linked to a plan are kept as its history."""
    from apps.esidata.models import (
        Asset,
        BlueprintItem,
        CharacterRoles,
        CharacterSkill,
        FeedStatus,
        IndustryJob,
        OwnerKind,
    )

    owner = {"owner_kind": OwnerKind.CHARACTER, "owner_id": character_id}
    with transaction.atomic():
        Asset.objects.filter(**owner).delete()
        BlueprintItem.objects.filter(**owner).delete()
        FeedStatus.objects.filter(**owner).delete()
        IndustryJob.objects.filter(**owner, links__isnull=True).delete()
        CharacterSkill.objects.filter(character_id=character_id).delete()
        CharacterRoles.objects.filter(character_id=character_id).delete()


def forget_unread_corps(corp_ids: set[int]) -> list[tuple[int, str]]:
    """Drop each corp feed no linked character may read any more. Returns (corp, feed) dropped."""
    from apps.esidata.access import role_holders
    from apps.esidata.models import (
        Asset,
        BlueprintItem,
        CorpDivision,
        Feed,
        FeedStatus,
        IndustryJob,
        OwnerKind,
    )
    from apps.esidata.sync import CORP_FEEDS

    dropped = []
    for corp_id in sorted(corp_ids):
        owner = {"owner_kind": OwnerKind.CORPORATION, "owner_id": corp_id}
        for cf in CORP_FEEDS:
            if role_holders([corp_id], cf.feed).exists():
                continue
            with transaction.atomic():
                if cf.feed == Feed.ASSETS:
                    Asset.objects.filter(**owner).delete()
                elif cf.feed == Feed.BLUEPRINTS:
                    BlueprintItem.objects.filter(**owner).delete()
                elif cf.feed == Feed.DIVISIONS:
                    CorpDivision.objects.filter(corporation_id=corp_id).delete()
                elif cf.feed == Feed.JOBS:
                    IndustryJob.objects.filter(**owner, links__isnull=True).delete()
                FeedStatus.objects.filter(**owner, feed=cf.feed).delete()
            dropped.append((corp_id, cf.feed.value))
    return dropped


def revoke_later(refresh_tokens: list[str]) -> None:
    """Revoke these refresh tokens at EVE SSO once the current transaction commits."""

    def revoke() -> None:
        for token in refresh_tokens:
            sso.revoke_refresh_token(token)

    if refresh_tokens:
        transaction.on_commit(revoke)


def stored_refresh_tokens(characters) -> list[str]:
    out = []
    for t in EsiToken.objects.filter(character__in=characters):
        try:
            out.append(crypto.decrypt(t.refresh_token))
        except Exception:  # a token stored under another key cannot be revoked; it is deleted
            log.warning("could not decrypt the token of %s to revoke it", t.character_id)
    return out


def character_corps(*characters: EveCharacter) -> set[int]:
    """The corps these characters are in, or held roles in: whose data may lose its reader."""
    from apps.esidata.models import CharacterRoles

    corps = {c.corporation_id for c in characters if c.corporation_id}
    corps |= set(
        CharacterRoles.objects.filter(character__in=characters)
        .exclude(corporation_id=None)
        .values_list("corporation_id", flat=True)
    )
    return corps


@dataclass
class Deleted:
    account: str
    characters: list[str] = field(default_factory=list)
    plans: int = 0
    corp_feeds_dropped: list[tuple[int, str]] = field(default_factory=list)


def delete_account(user: User) -> Deleted:
    """Delete an account and everything it owns (see the module docstring)."""
    characters = list(user.characters.all())
    ids = [c.character_id for c in characters]
    corps = character_corps(*characters)
    out = Deleted(account=str(user), characters=[c.name for c in characters])
    with transaction.atomic():
        revoke_later(stored_refresh_tokens(characters))
        out.plans = user.plans.count()
        user.delete()  # plans (lines, job links), stations and build rules cascade
        for cid in ids:
            forget_character(cid)
        EveCharacter.objects.filter(character_id__in=ids).delete()  # tokens cascade
        out.corp_feeds_dropped = forget_unread_corps(corps)
    log.info(
        "deleted account %s: %d characters, %d plans, corp feeds dropped %s",
        out.account,
        len(ids),
        out.plans,
        out.corp_feeds_dropped,
    )
    return out
