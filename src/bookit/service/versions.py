"""Versions of one article: several narrations of the same page, told apart by
which models made them and when, with credit to the people who paid for them.

Each version is its own articles row, and versions of a page share its `url`.
Quick tests are private and never count as versions.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ..providers import PROVIDERS
from .db import Article, Job, User
from . import store
from .scans import read_facts

WORKING = ("queued", "running")


def worth_showing():
    """SQL: shared articles that anyone may open, finished or not."""
    return and_(
        Article.max_chapters.is_(None),
        or_(Article.status.in_(("ready", *WORKING)), Article.chapters_done > 0),
    )


def find_versions(db: Session, urls: Iterable[str], user: User) -> list[Article]:
    """Every version of a page the user may see, the best one to offer first."""
    urls = list(urls)
    group = select(Article.url).where(Article.max_chapters.is_(None), or_(Article.url.in_(urls), Article.final_url.in_(urls)))
    found = db.scalars(
        select(Article).where(Article.url.in_(group), Article.max_chapters.is_(None),
                              or_(worth_showing(), Article.submitted_by == user.id))
        .order_by(Article.created_at.desc())
    ).all()
    rank = {"ready": 0, "running": 1, "queued": 1}
    return sorted(found, key=lambda a: (rank.get(a.status, 2), a.offline, -a.chapters_done if a.status not in rank else 0))


def credits(db: Session, articles: list[Article], user: User) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Who made each article: everyone who had chapters rewritten, or else whoever submitted it."""
    out: dict[uuid.UUID, list[dict[str, Any]]] = {a.id: [] for a in articles}
    rows = db.execute(
        select(Job.article_id, Job.user_id, User.name, Job.chapters_written, Job.options["provider"].astext)
        .outerjoin(User, User.id == Job.user_id)
        .where(Job.article_id.in_(out), Job.chapters_written > 0)
        .order_by(Job.created_at)
    )
    for article_id, user_id, name, chapters, provider in rows:
        label = PROVIDERS[provider].label if provider in PROVIDERS else None
        people = out[article_id]
        # One person's runs add up, unless they switched provider in between.
        same = next((c for c in people if c["_id"] == user_id and c["provider"] == label), None)
        if same:
            same["chapters"] += chapters
        else:
            people.append({"_id": user_id, "name": name, "me": user_id == user.id, "chapters": chapters, "provider": label})
    names = dict(db.execute(select(User.id, User.name).where(User.id.in_({a.submitted_by for a in articles if a.submitted_by}))).all())
    for a in articles:
        if not out[a.id]:
            out[a.id].append({"name": names.get(a.submitted_by), "me": a.submitted_by == user.id, "chapters": 0, "provider": None})
        for c in out[a.id]:
            c.pop("_id", None)
    return out


def _hash(a: Article) -> str | None:
    if a.content_hash is None:  # made before hashes were kept
        with store.reading(store.article(a.id)) as work:
            facts = read_facts(work)
        if facts:
            a.content_hash, a.words = facts.content_hash, facts.words
    return a.content_hash


def versions_out(db: Session, articles: list[Article], user: User, text: str | None = None) -> list[dict[str, Any]]:
    """`text` is the content hash to compare with, by default the first one's.
    same_text is None when that can't be told."""
    who = credits(db, articles, user)
    if text is None and articles:
        text = _hash(articles[0])
    return [
        {
            "id": str(a.id),
            "status": a.status,
            "created_at": a.created_at,
            "duration_seconds": a.duration_seconds,
            "offline": a.offline,
            "models": a.models,
            "cost_usd": round(a.cost_usd, 4),
            "words": a.words,
            "chapters_done": a.chapters_done,
            "chapters_total": a.chapters_total,
            "same_text": (h == text) if (h := _hash(a)) and text else None,
            "credits": who[a.id],
        }
        for a in articles
    ]
