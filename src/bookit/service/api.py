"""The Bookit HTTP API, and the built PWA at /.

Every route except sign-in needs a signed-in user: the library is visible to
signed-in users only. AI stages run with the submitting user's own key for the
AI provider they chose, stored encrypted (see crypto.py).
"""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Body, Cookie, Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import Text, and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONPATH, insert
from sqlalchemy.orm import Session

from ..fetch import FetchError, normalize_url
from ..llm import TIERS, load_config
from ..providers import PROVIDERS, provider_of_key
from . import auth, crypto
from .db import Article, Job, ListeningProgress, ProviderKey, User, get_db, now
from .keys import check_key, default_provider, saved_keys
from .settings import get_settings

log = logging.getLogger("bookit.api")

app = FastAPI(title="Bookit", docs_url="/api/docs", openapi_url="/api/openapi.json")

DB = Annotated[Session, Depends(get_db)]
Me = Annotated[User, Depends(auth.current_user)]


# --- sign-in ----------------------------------------------------------------


class LinkRequest(BaseModel):
    email: str


@app.post("/api/auth/request")
def request_link(body: LinkRequest, db: DB) -> dict[str, Any]:
    email = auth.normalize_email(body.email)
    link = auth.create_login_link(db, email)
    sent = auth.send_login_link(email, link)
    out: dict[str, Any] = {"sent": sent}
    if not sent and get_settings().dev_login_links:
        out["dev_link"] = link  # local instance without email: the page shows the link
    return out


@app.get("/api/auth/verify")
def verify(token: str, db: DB) -> Response:
    session_token = auth.redeem_login_token(db, token)
    if session_token is None:
        return RedirectResponse("/login?error=expired", status_code=303)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(
        auth.COOKIE, session_token, max_age=int(auth.SESSION_TTL.total_seconds()),
        httponly=True, samesite="lax", secure=get_settings().cookie_secure, path="/",
    )
    return resp


@app.post("/api/auth/logout")
def logout(db: DB, bookit_session: str | None = Cookie(default=None)) -> Response:
    auth.end_session(db, bookit_session)
    resp = Response(status_code=204)
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


# --- the signed-in user and their keys ----------------------------------------


def _submitted_today(db: Session, user: User) -> int:
    since = now() - timedelta(days=1)
    return db.scalar(select(func.count()).select_from(Job).where(Job.user_id == user.id, Job.created_at > since)) or 0


@app.get("/api/me")
def me(user: Me, db: DB) -> dict[str, Any]:
    s = get_settings()
    keys = saved_keys(db, user)
    models = load_config(s.config_path)["providers"]
    return {
        "email": user.email,
        "providers": [
            {
                "id": p.id,
                "label": p.label,
                "keys_url": p.keys_url,
                "placeholder": p.placeholder,
                "note": p.note,
                "models": [models[p.id][tier] for tier in reversed(TIERS)],
                "has_key": p.id in keys,
                "key_hint": keys[p.id].hint if p.id in keys else None,
            }
            for p in PROVIDERS.values()
        ],
        "default_provider": default_provider(db, user, keys),
        "submitted_today": _submitted_today(db, user),
        "daily_limit": s.daily_limit,
    }


class KeyBody(BaseModel):
    key: str = Field(min_length=20, max_length=300)


def _known_provider(provider: str) -> str:
    if provider not in PROVIDERS:
        raise HTTPException(404, "No such AI provider.")
    return provider


@app.put("/api/me/keys/{provider}")
def save_key(provider: str, body: KeyBody, user: Me, db: DB) -> dict[str, Any]:
    label = PROVIDERS[_known_provider(provider)].label
    key = body.key.strip()
    if any(c.isspace() for c in key):
        raise HTTPException(422, "An API key has no spaces in it.")
    # Checking a key sends it to the provider, so catch one pasted in the wrong place first.
    looks_like = provider_of_key(key)
    if looks_like and looks_like != provider:
        raise HTTPException(422, f"That looks like a key for {PROVIDERS[looks_like].label}, not {label}.")
    ok, warning = check_key(provider, key)
    if not ok:
        raise HTTPException(422, f"{label} says that key is not valid.")
    db.merge(ProviderKey(
        user_id=user.id, provider=provider, key_enc=crypto.encrypt(key, str(user.id), provider),
        hint=key[-4:], updated_at=now(),
    ))
    db.commit()
    return {"saved": True, "key_hint": key[-4:], "warning": warning}


@app.delete("/api/me/keys/{provider}", status_code=204)
def delete_key(provider: str, user: Me, db: DB) -> None:
    row = db.get(ProviderKey, (user.id, _known_provider(provider)))
    if row is not None:
        db.delete(row)
        db.commit()


# --- articles -----------------------------------------------------------------


def _latest_job(db: Session, article_id: uuid.UUID) -> Job | None:
    return db.scalar(select(Job).where(Job.article_id == article_id).order_by(Job.created_at.desc()).limit(1))


def _job_out(job: Job | None, user: User) -> dict[str, Any] | None:
    if job is None:
        return None
    return {
        "id": str(job.id),
        "status": job.status,
        "stage": job.stage,
        "error": job.error,
        "cost_usd": round(job.cost_usd, 4),
        "mine": job.user_id == user.id,
        "offline": bool(job.options.get("offline")),
        "provider": job.options.get("provider"),
        "log": job.log[-30:],
        "created_at": job.created_at,
        "finished_at": job.finished_at,
    }


def _article_out(a: Article, user: User, progress: ListeningProgress | None = None, listeners: int = 0) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "url": a.final_url or a.url,
        "status": a.status,
        "title": a.title or a.url,
        "author": a.author,
        "site_name": a.site_name,
        "published": a.published,
        "blurb": a.blurb,
        "tags": a.tags,
        "duration_seconds": a.duration_seconds,
        "audio_bytes": a.audio_bytes,
        "offline": a.offline,
        "max_chapters": a.max_chapters,
        "cost_usd": round(a.cost_usd, 4),
        "models": a.models,
        "has_cover": bool(a.cover_file),
        "mine": a.submitted_by == user.id,
        "created_at": a.created_at,
        "position_seconds": progress.position_seconds if progress else 0,
        "finished": progress.finished if progress else False,
        "listened_at": progress.position_at if progress and progress.listened else None,
        "in_library": progress is not None and progress.saved_at is not None,
        "listeners": listeners,
    }


# Pressing play saves a position straight away, so an article only enters the
# listener's history and library, and counts towards its popularity, after this
# long (or after finishing a shorter article).
LISTENED_SECONDS = 30


def _listener_counts():
    """How many different people have listened to each article."""
    p = ListeningProgress
    return (
        select(p.article_id, func.count().label("listeners"))
        .where(p.listened)
        .group_by(p.article_id)
        .subquery()
    )


def _my_row(db: Session, user: User, article_id: uuid.UUID) -> ListeningProgress:
    """The user's row for an article, created if needed and locked for the update."""
    key = {"user_id": user.id, "article_id": article_id}
    db.execute(insert(ListeningProgress).values(**key, position_seconds=0, finished=False).on_conflict_do_nothing())
    return db.scalars(select(ListeningProgress).filter_by(**key).with_for_update()).one()


@app.get("/api/articles")
def list_articles(
    user: Me,
    db: DB,
    view: Literal["shared", "library", "history"] = "shared",
    q: Annotated[str, Query(max_length=200)] = "",
    sort: Literal["recent", "popular"] = "recent",
    limit: Annotated[int, Query(ge=1, le=500)] = 500,
) -> list[dict[str, Any]]:
    """Articles in one of three views.

    `shared`: every finished article, for everyone. `library`: the user's own
    library, with their quick tests and articles still in progress or failed.
    `history`: what they have listened to, latest first.

    Every word of `q` has to appear somewhere in the article's details; title
    matches come first. `sort=popular` lists only articles someone has listened to.
    """
    counts = _listener_counts()
    listeners = func.coalesce(counts.c.listeners, 0)
    stmt = (
        select(Article, ListeningProgress, listeners)
        .outerjoin(counts, counts.c.article_id == Article.id)
        .outerjoin(ListeningProgress, and_(ListeningProgress.article_id == Article.id,
                                           ListeningProgress.user_id == user.id))
    )
    if view == "shared":
        stmt = stmt.where(Article.status == "ready", Article.max_chapters.is_(None))
    elif view == "library":
        unshared = or_(Article.status != "ready", Article.max_chapters.is_not(None))
        stmt = stmt.where(or_(ListeningProgress.saved_at.is_not(None),
                              and_(Article.submitted_by == user.id, unshared)))
    else:
        stmt = stmt.where(ListeningProgress.listened)
    words = q.split()
    if words:
        fields = [
            Article.title, Article.author, Article.site_name, Article.blurb, Article.url,
            cast(Article.tags, Text),
            # Chapter and sub-heading titles, without the JSON around them.
            cast(func.jsonb_path_query_array(Article.chapters, cast("$.**.title", JSONPATH)), Text),
        ]
        stmt = stmt.where(*(or_(*(f.icontains(w, autoescape=True) for f in fields)) for w in words))
        stmt = stmt.order_by(and_(*(Article.title.icontains(w, autoescape=True) for w in words)).desc())
    if sort == "popular":
        stmt = stmt.where(listeners > 0).order_by(listeners.desc())
    if view == "library":
        stmt = stmt.order_by(func.coalesce(ListeningProgress.saved_at, Article.created_at).desc())
    elif view == "history":
        stmt = stmt.order_by(ListeningProgress.position_at.desc())
    rows = db.execute(stmt.order_by(Article.created_at.desc()).limit(limit)).all()
    return [_article_out(a, user, p, n) for a, p, n in rows]


class SubmitBody(BaseModel):
    url: str = Field(max_length=4000)
    offline: bool = False  # no AI: read prose as is, announce code and tables
    provider: str | None = None  # None: the one used last
    max_chapters: int | None = Field(default=None, ge=1, le=200)  # for quick tests


def _choose_provider(db: Session, user: User, wanted: str | None) -> str:
    keys = saved_keys(db, user)
    if wanted is not None:
        if _known_provider(wanted) not in keys:
            raise HTTPException(409, f"Add your {PROVIDERS[wanted].label} API key in Settings first.")
        return wanted
    provider = default_provider(db, user, keys)
    if provider is None:
        raise HTTPException(409, "Add an API key in Settings first, or choose “without AI”.")
    return provider


def _queue_job(db: Session, article: Article, user: User, offline: bool, provider: str | None) -> Job:
    s = get_settings()
    if _submitted_today(db, user) >= s.daily_limit:
        raise HTTPException(429, f"You've hit today's limit of {s.daily_limit} articles.")
    options: dict[str, Any] = {"offline": offline, "max_chapters": article.max_chapters}
    if not offline:
        options["provider"] = _choose_provider(db, user, provider)
    job = Job(article_id=article.id, user_id=user.id, options=options)
    article.status = "queued"
    article.offline = offline
    db.add(job)
    return job


def _find_submitted(db: Session, body: SubmitBody, url: str, user: User) -> Article | None:
    """The article a submission would repeat, if there is one."""
    same_url = select(Article).where(or_(Article.url == url, Article.final_url == url))
    if body.max_chapters is None:
        return db.scalar(same_url.where(Article.max_chapters.is_(None)))
    # A quick test only repeats the same person's test with the same settings.
    provider = None if body.offline else _choose_provider(db, user, body.provider)
    tests = db.scalars(same_url.where(
        Article.submitted_by == user.id, Article.max_chapters == body.max_chapters, Article.offline == body.offline))
    for a in tests:
        job = _latest_job(db, a.id)
        if job is not None and job.options.get("provider") == provider:
            return a
    return None


@app.post("/api/articles")
def submit(body: SubmitBody, user: Me, db: DB) -> dict[str, Any]:
    try:
        url = normalize_url(body.url)
    except FetchError as e:
        raise HTTPException(422, str(e))
    article = _find_submitted(db, body, url, user)
    existing = article is not None and article.status in ("ready", "queued", "running")
    if article is None:
        article = Article(url=url, submitted_by=user.id, max_chapters=body.max_chapters)
        db.add(article)
        db.flush()
    if not existing:
        _queue_job(db, article, user, body.offline, body.provider)
    mine = _my_row(db, user, article.id)
    mine.saved_at = mine.saved_at or now()
    db.commit()
    return {"article": _article_out(article, user, mine), "existing": existing}


def _get_article(db: Session, article_id: uuid.UUID, user: User) -> Article:
    """An article the user may see: their own, a finished shared one, or a
    shared one still in progress that they also asked for."""
    a = db.get(Article, article_id)
    if a is not None and a.submitted_by != user.id:
        if a.max_chapters is not None:
            a = None
        elif a.status != "ready":
            mine = db.get(ListeningProgress, (user.id, a.id))
            if mine is None or mine.saved_at is None:
                a = None
    if a is None:
        raise HTTPException(404, "No such article.")
    return a


@app.get("/api/articles/{article_id}")
def get_article(article_id: uuid.UUID, user: Me, db: DB) -> dict[str, Any]:
    a = _get_article(db, article_id, user)
    progress = db.get(ListeningProgress, (user.id, a.id))
    out = _article_out(a, user, progress)
    out["chapters"] = a.chapters
    out["job"] = _job_out(_latest_job(db, a.id), user)
    return out


class RetryBody(BaseModel):
    offline: bool | None = None  # None: same as last time
    provider: str | None = None  # None: the one used last


@app.post("/api/articles/{article_id}/retry")
def retry(article_id: uuid.UUID, user: Me, db: DB, body: RetryBody = Body(default_factory=RetryBody)) -> dict[str, Any]:
    """Run a failed article again. Finished stages are kept, so it resumes."""
    a = _get_article(db, article_id, user)
    if a.status in ("queued", "running"):
        raise HTTPException(409, "It's already in the queue.")
    if a.status == "ready":
        raise HTTPException(409, "It's already done.")
    offline = a.offline if body.offline is None else body.offline
    _queue_job(db, a, user, offline, body.provider)
    db.commit()
    return _article_out(a, user)


@app.delete("/api/articles/{article_id}", status_code=204)
def delete_article(article_id: uuid.UUID, user: Me, db: DB) -> None:
    """Whoever submitted an article can take it down (files included), unless
    someone else has it in their library."""
    a = _get_article(db, article_id, user)
    if a.submitted_by != user.id:
        raise HTTPException(403, "Only the person who added it can delete it.")
    if a.status == "running":
        raise HTTPException(409, "Wait for it to finish or fail first.")
    others = db.scalar(select(func.count()).select_from(ListeningProgress).where(
        ListeningProgress.article_id == a.id, ListeningProgress.user_id != user.id,
        ListeningProgress.saved_at.is_not(None)))
    if others:
        raise HTTPException(409, "Someone else has this in their library, so it can't be deleted. "
                                 "You can still remove it from yours.")
    shutil.rmtree(get_settings().work_root / str(a.id), ignore_errors=True)
    db.delete(a)
    db.commit()


def _article_file(a: Article, name: str | None) -> Path:
    if not name:
        raise HTTPException(404, "Not available.")
    path = get_settings().work_root / str(a.id) / name
    if not path.is_file():
        raise HTTPException(404, "Not available.")
    return path


@app.get("/api/articles/{article_id}/audio")
def audio(article_id: uuid.UUID, user: Me, db: DB) -> FileResponse:
    a = _get_article(db, article_id, user)
    path = _article_file(a, a.audio_file if a.status == "ready" else None)
    name = "".join(c for c in (a.title or "article") if c.isalnum() or c in " -_")[:80].strip() or "article"
    # FileResponse answers Range requests, which Safari needs to seek.
    return FileResponse(path, media_type="audio/mp4", filename=f"{name}.m4a", content_disposition_type="inline")


@app.get("/api/articles/{article_id}/cover")
def cover(article_id: uuid.UUID, user: Me, db: DB) -> FileResponse:
    a = _get_article(db, article_id, user)
    path = _article_file(a, a.cover_file)
    return FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


class ProgressBody(BaseModel):
    position_seconds: float = Field(ge=0)
    finished: bool = False  # played to the end; never un-marks an article as read
    at: AwareDatetime | None = None  # when it was reached, for places saved while offline


@app.put("/api/articles/{article_id}/progress", status_code=204)
def save_progress(article_id: uuid.UUID, body: ProgressBody, user: Me, db: DB) -> None:
    a = _get_article(db, article_id, user)
    p = _my_row(db, user, a.id)
    at = min(body.at or now(), now())
    # A place synced late must not overwrite a newer one from another device.
    if p.position_at is None or at >= p.position_at:
        p.position_seconds = body.position_seconds
        p.position_at = at
    if body.finished:
        p.finished = True
    if not p.listened and (body.finished or body.position_seconds >= LISTENED_SECONDS):
        p.listened = True
        # Once only, so taking it out of the library afterwards sticks.
        p.saved_at = p.saved_at or now()
    db.commit()


class MineBody(BaseModel):
    in_library: bool | None = None
    finished: bool | None = None  # marked as read


@app.patch("/api/articles/{article_id}/mine", status_code=204)
def update_mine(article_id: uuid.UUID, body: MineBody, user: Me, db: DB) -> None:
    """Put an article in or out of the user's library, or mark it read or unread."""
    a = _get_article(db, article_id, user)
    p = _my_row(db, user, a.id)
    if body.in_library is not None:
        p.saved_at = (p.saved_at or now()) if body.in_library else None
    if body.finished is not None:
        p.finished = body.finished
    db.commit()


@app.get("/api/health")
def health(db: DB) -> dict[str, Any]:
    queued = db.scalar(select(func.count()).select_from(Job).where(Job.status == "queued")) or 0
    return {"ok": True, "queued": queued, "time": datetime.now().isoformat()}


# --- the PWA ----------------------------------------------------------------


def _mount_web() -> None:
    web = get_settings().web_dir
    if not web or not (web / "index.html").exists():
        return
    if (web / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=web / "assets"), name="assets")
    index = web / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404)
        candidate = (web / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(web.resolve()):
            # The service worker must not be cached, so updates reach users.
            headers = {"Cache-Control": "no-cache"} if path in ("sw.js", "index.html") else None
            return FileResponse(candidate, headers=headers)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


_mount_web()
