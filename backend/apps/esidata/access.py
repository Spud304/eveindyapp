"""Who may read corp data. Corp feeds are fetched with one director's token; an account may
read a corp's snapshot only if one of its own characters holds a role that ESI would require
for that feed in that corp. Viewers of shared plans never read these tables directly."""

from django.db.models import F

from apps.accounts.models import User

from .models import CharacterRoles, Feed
from .sync import CORP_FEEDS


def readable_corp_feeds(user: User) -> dict[int, set[Feed]]:
    """corporation_id -> feeds this account may read."""
    out: dict[int, set[Feed]] = {}
    # Only characters with a working token count: a revoked or rejected token, or a transfer
    # (which drops the token), ends access instead of leaving the last roles in force.
    rows = CharacterRoles.objects.filter(
        character__user=user,
        character__esi_token__isnull=False,
        character__esi_token__refresh_failed_at__isnull=True,
    ).select_related("character")
    for r in rows:
        if r.corporation_id is None or r.corporation_id != r.character.corporation_id:
            continue  # roles are from a corp the character has since left
        for cf in CORP_FEEDS:
            if r.has(*cf.roles):
                out.setdefault(r.corporation_id, set()).add(cf.feed)
    return out


def role_holders(corps, feed: Feed):
    """CharacterRoles of linked characters with a working token that hold `feed`'s role in
    one of `corps` (and are still in it): the characters whose accounts may read that feed."""
    from django.db.models import Q

    roles = next(cf.roles for cf in CORP_FEEDS if cf.feed == feed)
    has_role = Q()
    for role in roles:
        has_role |= Q(roles__contains=[role])
    return CharacterRoles.objects.filter(
        has_role,
        corporation_id__in=corps,
        character__corporation_id=F("corporation_id"),
        character__user__isnull=False,
        character__esi_token__isnull=False,
        character__esi_token__refresh_failed_at__isnull=True,
    )


def other_readers(user: User, feed: Feed) -> dict[int, int]:
    """corporation_id -> how many other accounts also read this feed of a corp this account
    reads. Reservation is per account, so their plans may count the same corp stock."""
    from django.db.models import Count

    corps = [c for c, feeds in readable_corp_feeds(user).items() if feed in feeds]
    if not corps:
        return {}
    rows = (
        role_holders(corps, feed)
        .exclude(character__user=user)
        .values("corporation_id")
        .annotate(accounts=Count("character__user", distinct=True))
    )
    return {r["corporation_id"]: r["accounts"] for r in rows}


def readable_corp_q(user: User):
    """FeedStatus rows of the corp feeds this account may read, feed by feed."""
    from django.db.models import Q

    from .models import OwnerKind

    q = Q(pk__in=[])
    for corp_id, feeds in readable_corp_feeds(user).items():
        q |= Q(owner_kind=OwnerKind.CORPORATION, owner_id=corp_id, feed__in=feeds)
    return q


def shown_error(status, own_character_ids: set[int]) -> str:
    """A corp feed's error as this account may see it. The token that failed may be another
    account's character, and its error names that character and its SSO error."""
    source = status.source_character_id
    if status.owner_kind == "corporation" and source and source not in own_character_ids:
        return "last sync failed" if status.error else ""
    return status.error


def owner_q(user: User, feed: Feed):
    """Rows of a feed this account may read: its characters', plus each corp where one of its
    characters holds the feed's role."""
    from django.db.models import Q

    from .models import OwnerKind

    q = Q(owner_kind=OwnerKind.CHARACTER, owner_id__in=user.characters.values("character_id"))
    for corp_id, feeds in readable_corp_feeds(user).items():
        if feed in feeds:
            q |= Q(owner_kind=OwnerKind.CORPORATION, owner_id=corp_id)
    return q
