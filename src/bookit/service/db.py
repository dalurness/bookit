"""Database tables and sessions (Postgres, SQLAlchemy 2).

The schema is managed by Alembic (see migrations/); the API runs
`alembic upgrade head` on start.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Integer,
    LargeBinary,
    String,
    Text,
    create_engine,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .settings import get_settings


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB, datetime: DateTime(timezone=True)}


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(String(320), unique=True)  # lower case; an email address on older accounts
    password_hash: Mapped[str | None] = mapped_column(String(200))  # None: not set yet, so nobody can sign in with one
    name: Mapped[str | None] = mapped_column(String(40))  # shown to others as credit; usernames never are
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ProviderKey(Base):
    """A user's API key for one AI provider, AES-GCM encrypted (see crypto.py).
    Only the last four characters are kept in the clear, to show which key is saved."""

    __tablename__ = "provider_keys"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)  # an id from providers.PROVIDERS
    key_enc: Mapped[bytes] = mapped_column(LargeBinary)
    hint: Mapped[str] = mapped_column(String(8))
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class LoginAttempt(Base):
    """A wrong password or a new account, kept for a few minutes to limit both."""

    __tablename__ = "login_attempts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(320))
    address: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AuthSession(Base):
    """A signed-in browser. The cookie holds the token; the table holds its hash."""

    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]


class Article(Base):
    """One narration of an article, shared by every user.

    A page can have several versions, each its own row with the same `url`; the
    audio of a finished one never changes. Quick tests (max_chapters set) are
    private to whoever ran them.
    """

    __tablename__ = "articles"
    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    url: Mapped[str] = mapped_column(Text, index=True)  # normalized submitted URL, the same for every version
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued, running, ready, failed, stopped
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    offline: Mapped[bool] = mapped_column(default=False)  # narrated without AI
    max_chapters: Mapped[int | None] = mapped_column(Integer)  # a quick test of the first chapters
    chapters_done: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # rewritten so far
    chapters_total: Mapped[int | None] = mapped_column(Integer)  # to be narrated
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=now)

    # Filled in as the pipeline learns them.
    final_url: Mapped[str | None] = mapped_column(Text)
    words: Mapped[int | None] = mapped_column(Integer)
    content_hash: Mapped[str | None] = mapped_column(String(64))  # of the text, to tell whether the page changed
    title: Mapped[str] = mapped_column(Text, default="")
    author: Mapped[str] = mapped_column(Text, default="")
    site_name: Mapped[str] = mapped_column(Text, default="")
    published: Mapped[str] = mapped_column(String(32), default="")
    blurb: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[Any]] = mapped_column(default=list)
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    chapters: Mapped[list[Any]] = mapped_column(default=list)  # manifest.json's nested chapters
    models: Mapped[list[Any]] = mapped_column(default=list)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    audio_file: Mapped[str | None] = mapped_column(Text)  # relative to the article's work directory
    audio_bytes: Mapped[int | None] = mapped_column(BigInteger)
    cover_file: Mapped[str | None] = mapped_column(Text)


class Job(Base):
    """A run of the pipeline for an article. The jobs table is the queue:
    workers claim the oldest queued row with FOR UPDATE SKIP LOCKED."""

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    article_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued, running, done, failed
    stage: Mapped[str | None] = mapped_column(String(16))
    # offline, max_chapters, provider, max_usd, estimate_usd (uncorrected), expected_usd (as shown)
    options: Mapped[dict[str, Any]] = mapped_column(default=dict)
    progress: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")  # done and total in this stage
    chapters_written: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # by this job
    cancel_requested: Mapped[bool] = mapped_column(default=False, server_default=false())
    log: Mapped[list[Any]] = mapped_column(default=list)  # [{"t": iso time, "msg": ...}]
    error: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)  # this job only; the article has the total
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    worker: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    heartbeat_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class ListeningProgress(Base):
    """What one user has done with one article: their place in it, whether it
    is marked read, and whether it is in their library and listening queue."""

    __tablename__ = "listening_progress"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    article_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True)
    position_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    position_at: Mapped[datetime | None]  # when that position was reached
    finished: Mapped[bool] = mapped_column(default=False)  # read: played to the end, or marked by hand
    listened: Mapped[bool] = mapped_column(default=False, server_default=false())  # long enough to count
    saved_at: Mapped[datetime | None]  # in the user's library since; None: not in it
    queue_position: Mapped[int | None] = mapped_column(Integer)  # lowest plays first; None: not in the queue
    queued_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=now)


@lru_cache
def engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def _sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(engine(), expire_on_commit=False)


@contextmanager
def session() -> Iterator[Session]:
    with _sessionmaker()() as s:
        yield s


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    with _sessionmaker()() as s:
        yield s
