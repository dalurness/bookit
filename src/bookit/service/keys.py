"""Users' AI provider keys: checking them before they are saved, and choosing one."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..providers import PROVIDERS, ProviderError, connect
from .db import Job, ProviderKey, User


def check_key(provider: str, key: str) -> tuple[bool, str | None]:
    """Returns (usable, warning).

    A key the provider rejects as invalid is not usable. When the provider
    cannot be reached, or answers with anything but a clear yes or no, the key
    is saved anyway with a warning: the first article will tell for sure.
    """
    label = PROVIDERS[provider].label
    try:
        connect(provider, key, timeout=15.0, retries=0).verify()
    except ProviderError as e:
        if e.kind == "auth":
            return False, None
        if e.kind == "unreachable":
            return True, f"Saved, but {label} couldn't be reached to check it, so it isn't verified yet."
        return True, f"Saved, but {label} answered {e.status} when checking it, so it isn't verified yet."
    return True, None


def saved_keys(db: Session, user: User) -> dict[str, ProviderKey]:
    rows = db.scalars(select(ProviderKey).where(ProviderKey.user_id == user.id).order_by(ProviderKey.updated_at))
    return {k.provider: k for k in rows if k.provider in PROVIDERS}


def default_provider(db: Session, user: User, keys: dict[str, ProviderKey]) -> str | None:
    """The provider the user last used, if its key is still saved, else the first one they added."""
    used = db.scalars(
        select(Job.options["provider"].astext)
        .where(Job.user_id == user.id, Job.options["provider"].astext.in_(list(keys)))
        .order_by(Job.created_at.desc())
        .limit(1)
    ).first()
    return used or next(iter(keys), None)
