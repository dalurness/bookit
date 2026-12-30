"""The Bookit HTTP API, and the built PWA at /.

Every route except sign-in needs a signed-in user: the library is visible to
signed-in users only. AI stages run with the submitting user's own key for the
AI provider they chose, stored encrypted (see crypto.py).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import Body, Cookie, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import Text, and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONPATH, insert
from sqlalchemy.orm import Session

from ..fetch import FetchError, normalize_url
from ..llm import TIERS, load_config
from ..providers import PROVIDERS, provider_of_key
from . import auth, crypto, scans, store
from .db import Article, Job, ListeningProgress, ProviderKey, User, get_db, now
from .keys import check_key, default_provider, saved_keys
from .settings import get_settings
from .versions import WORKING, credits, find_versions, versions_out, worth_showing

log = logging.getLogger("bookit.api")

app = FastAPI(title="Bookit", docs_url="/api/docs", openapi_url="/api/openapi.json")

# "function": the connection goes back to the pool when the route returns. By
# default it would be held until the answer is sent, and audio can take minutes.
DB = Annotated[Session, Depends(get_db, scope="function")]
Me = Annotated[User, Depends(auth.current_user)]


# --- sign-in ----------------------------------------------------------------


class Credentials(BaseModel):
    username: str = Field(max_length=320)
    password: str = Field(max_length=1000)


def _address(request: Request) -> str:
    return request.client.host if request.client else ""


def _set_cookie(resp: Response, session_token: str) -> None:
    resp.set_cookie(
        auth.COOKIE, session_token, max_age=int(auth.SESSION_TTL.total_seconds()),
        httponly=True, samesite="lax", secure=get_settings().cookie_secure, path="/",
    )


@app.get("/api/auth/options")
def auth_options() -> dict[str, bool]:
    """What the sign-in page should offer."""
    return {"signup": get_settings().allow_signup}


@app.post("/api/auth/login", status_code=204)
def login(body: Credentials, request: Request, response: Response, db: DB) -> None:
    _set_cookie(response, auth.sign_in(db, body.username, body.password, _address(request)))


@app.post("/api/auth/signup", status_code=204)
def signup(body: Credentials, request: Request, response: Response, db: DB) -> None:
    if not get_settings().allow_signup:
        raise HTTPException(403, "New accounts are closed on this server.")
    _set_cookie(response, auth.sign_up(db, body.username, body.password, _address(request)))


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
def me(user: Me, db: DB, response: Response, bookit_session: str = Cookie()) -> dict[str, Any]:
    # The app asks this each time it opens, so a session in use never runs out.
    if auth.renew_session(db, bookit_session):
        _set_cookie(response, bookit_session)
    s = get_settings()
    keys = saved_keys(db, user)
    models = load_config(s.config_path)["providers"]
    return {
        "username": user.username,
        # Copies of the app from before passwords compare this to tell whether
        # someone else signed in, and delete the device's downloads if it changes.
        "email": user.username,
        "has_password": user.password_hash is not None,
        "name": user.name,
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


class NameBody(BaseModel):
    name: str = Field(max_length=40)


@app.put("/api/me/name", status_code=204)
def save_name(body: NameBody, user: Me, db: DB) -> None:
    """The name others see on audiobooks this user helped make. Empty: none."""
    user.name = " ".join(body.name.split()) or None
    db.commit()


class PasswordBody(BaseModel):
    current: str = Field(default="", max_length=1000)
    new: str = Field(max_length=1000)


@app.put("/api/me/password", status_code=204)
def save_password(body: PasswordBody, user: Me, request: Request, db: DB, bookit_session: str = Cookie()) -> None:
    """Change the password, or set the first one. Signs out every other browser."""
    auth.check_new_password(body.new)
    if user.password_hash and not auth.verify_password(db, user, user.username, body.current, _address(request)):
        raise HTTPException(403, "That isn't your current password.")
    auth.set_password(db, user, body.new, keep_session=bookit_session)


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
    db.commit()  # don't hold a connection while the provider answers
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
    mine = job.user_id == user.id
    return {
        "id": str(job.id),
        "status": job.status,
        "stage": job.stage,
        "progress": job.progress,
        "stopping": job.cancel_requested and job.status == "running",
        "error": job.error if mine else None,  # may be about their key or their account
        "expected_usd": job.options.get("expected_usd"),
        "max_usd": job.options.get("max_usd"),
        "cost_usd": round(job.cost_usd, 4),
        "mine": mine,
        "offline": bool(job.options.get("offline")),
        "provider": job.options.get("provider"),
        "log": job.log[-30:] if mine else [],
        "created_at": job.created_at,
        "finished_at": job.finished_at,
    }


def _article_out(a: Article, user: User, progress: ListeningProgress | None = None, listeners: int = 0, versions: int = 1) -> dict[str, Any]:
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
        "words": a.words,
        "chapters_done": a.chapters_done,
        "chapters_total": a.chapters_total,
        "versions": versions,
    }


# Pressing play saves a position straight away, so an article only enters the
# listener's history and library, and counts towards its popularity, after this
# long (or after finishing a shorter article).
LISTENED_SECONDS = 30


def _listener_counts():
    """How many different people have listened to each page, in any version."""
    p = ListeningProgress
    return (
        select(Article.url, func.count(p.user_id.distinct()).label("listeners"))
        .join(p, p.article_id == Article.id)
        .where(p.listened, Article.max_chapters.is_(None))
        .group_by(Article.url)
        .subquery()
    )


def _shown_versions(user: User):
    """The one version of each page to list: the one the user has listened to,
    else the newest, with any rewritten one ahead of one read without AI."""
    p = ListeningProgress
    mine_first = func.coalesce(p.listened, False).desc()
    order = (mine_first, Article.offline, Article.created_at.desc())
    return (
        select(
            Article.id,
            func.row_number().over(partition_by=Article.url, order_by=order).label("place"),
            func.count().over(partition_by=Article.url).label("versions"),
        )
        .outerjoin(p, and_(p.article_id == Article.id, p.user_id == user.id))
        .where(Article.status == "ready", Article.max_chapters.is_(None))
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
    view: Literal["shared", "library", "history", "unfinished"] = "shared",
    q: Annotated[str, Query(max_length=200)] = "",
    sort: Literal["recent", "popular"] = "recent",
    limit: Annotated[int, Query(ge=1, le=500)] = 500,
) -> list[dict[str, Any]]:
    """Articles in one of four views.

    `shared`: every finished article, for everyone, one version of each.
    `unfinished`: work someone stopped or that failed, which anyone can
    continue, unless the page has a finished version. `library`: the user's own
    library, with their quick tests and articles still in progress or failed.
    `history`: what they have listened to, latest first.

    Every word of `q` has to appear somewhere in the article's details; title
    matches come first. `sort=popular` lists only articles someone has listened to.
    """
    counts = _listener_counts()
    listeners = func.coalesce(counts.c.listeners, 0)
    shown = _shown_versions(user)
    stmt = (
        select(Article, ListeningProgress, listeners, func.coalesce(shown.c.versions, 1))
        .outerjoin(counts, counts.c.url == Article.url)
        .outerjoin(shown, shown.c.id == Article.id)
        .outerjoin(ListeningProgress, and_(ListeningProgress.article_id == Article.id,
                                           ListeningProgress.user_id == user.id))
    )
    if view == "shared":
        stmt = stmt.where(shown.c.place == 1)
    elif view == "unfinished":
        finished = select(Article.url).where(Article.status == "ready", Article.max_chapters.is_(None))
        stmt = stmt.where(worth_showing(), Article.status.in_(("stopped", "failed")), ~Article.offline,
                          Article.url.not_in(finished))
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
    return [_article_out(a, user, p, n, v) for a, p, n, v in rows]


class ScanBody(BaseModel):
    url: str = Field(max_length=4000)


# Less than this usually means a login wall, or a page built by JavaScript.
FEW_WORDS = 150


def _scan_out(db: Session, user: User, scan_id: uuid.UUID, max_chapters: int | None = None) -> dict[str, Any]:
    with store.reading(scans.scan_place(user, scan_id)) as work:
        return _describe_scan(db, user, scan_id, work, max_chapters)


def _describe_scan(db: Session, user: User, scan_id: uuid.UUID, work: Path, max_chapters: int | None) -> dict[str, Any]:
    facts = scans.read_facts(work)
    if facts is None:
        raise HTTPException(404, "That scan has expired. Scan the link again.")
    limit = get_settings().max_words
    stats = [c.stats for c in facts.chapters]
    out = {
        "id": str(scan_id),
        "url": facts.url,
        "title": facts.meta.title or facts.url,
        "author": facts.meta.author,
        "site_name": facts.meta.site_name,
        "words": facts.words,
        "chapters": len(facts.chapters),
        "code_blocks": sum(s.code_blocks for s in stats),
        "tables": sum(s.tables for s in stats),
        "images": sum(s.images for s in stats),
        "demos": sum(s.interactive for s in stats),
        "few_words": facts.words < FEW_WORDS,
        "max_words": limit if facts.words > limit else None,  # set: too long to narrate
        "estimate": scans.estimate_work(db, work, list(saved_keys(db, user)), max_chapters, facts),
        "versions": versions_out(db, find_versions(db, scans.scan_urls(work, facts), user), user, facts.content_hash),
    }
    db.commit()  # hashes filled in for older versions
    return out


@app.post("/api/scans")
def scan(body: ScanBody, user: Me, db: DB) -> dict[str, Any]:
    """Measure an article without spending anything: its size, what each of the
    user's providers would cost, and the versions that already exist."""
    db.commit()  # don't hold a connection while the page is fetched
    try:
        scan_id = scans.scan(user, normalize_url(body.url))
    except (FetchError, scans.ScanError) as e:
        raise HTTPException(422, str(e))
    return _scan_out(db, user, scan_id)


@app.get("/api/scans/{scan_id}")
def get_scan(
    scan_id: uuid.UUID, user: Me, db: DB, max_chapters: Annotated[int | None, Query(ge=1, le=200)] = None
) -> dict[str, Any]:
    return _scan_out(db, user, scan_id, max_chapters)


Limit = Annotated[float | None, Field(gt=0, le=50)]


class SubmitBody(BaseModel):
    url: str = Field(max_length=4000)
    offline: bool = False  # no AI: read prose as is, announce code and tables
    provider: str | None = None  # None: the one used last
    max_chapters: int | None = Field(default=None, ge=1, le=200)  # for quick tests
    scan_id: uuid.UUID | None = None  # narrate the text that was scanned
    max_usd: Limit = None  # stop once this much is spent; None: the server's default
    new_version: bool = False  # make another one even if the page has been narrated
    queue: bool = False  # also put it at the end of the user's listening queue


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


def _queue_job(db: Session, article: Article, user: User, offline: bool, provider: str | None, max_usd: float | None) -> Job:
    s = get_settings()
    if _submitted_today(db, user) >= s.daily_limit:
        raise HTTPException(429, f"You've hit today's limit of {s.daily_limit} articles.")
    options: dict[str, Any] = {"offline": offline, "max_chapters": article.max_chapters}
    if not offline:
        provider = options["provider"] = _choose_provider(db, user, provider)
        options["max_usd"] = max_usd or load_config(s.config_path)["budget"]["max_usd_per_article"]
        with store.reading(store.article(article.id)) as work:
            left = scans.estimate_work(db, work, [provider], article.max_chapters)
        if left:
            options["estimate_usd"] = left["costs"][0]["raw_usd"]
            options["expected_usd"] = left["costs"][0]["usd"]
    job = Job(article_id=article.id, user_id=user.id, options=options)
    article.status = "queued"
    article.offline = offline
    db.add(job)
    return job


def _find_submitted(db: Session, body: SubmitBody, urls: list[str], user: User) -> Article | None:
    """The article a submission would repeat, if there is one."""
    if body.max_chapters is None:
        # Unfinished work is only picked up by a submission of the same kind.
        return next((a for a in find_versions(db, urls, user)
                     if a.status in ("ready", *WORKING) or a.offline == body.offline), None)
    # A quick test only repeats the same person's test with the same settings.
    provider = None if body.offline else _choose_provider(db, user, body.provider)
    tests = db.scalars(select(Article).where(
        or_(Article.url.in_(urls), Article.final_url.in_(urls)),
        Article.submitted_by == user.id, Article.max_chapters == body.max_chapters, Article.offline == body.offline))
    for a in tests:
        job = _latest_job(db, a.id)
        if job is not None and job.options.get("provider") == provider:
            return a
    return None


@app.post("/api/articles")
def submit(body: SubmitBody, user: Me, db: DB) -> dict[str, Any]:
    if body.scan_id is None:
        return _submit(body, user, db, None)
    with store.reading(scans.scan_place(user, body.scan_id)) as scanned:
        return _submit(body, user, db, scanned)


def _submit(body: SubmitBody, user: User, db: Session, scanned: Path | None) -> dict[str, Any]:
    try:
        url = normalize_url(body.url)
    except FetchError as e:
        raise HTTPException(422, str(e))
    urls, facts = [url], None
    if scanned:
        facts = scans.read_facts(scanned)
        if facts is None:
            raise HTTPException(404, "That scan has expired. Scan the link again.")
        urls = scans.scan_urls(scanned, facts)
        if url not in urls:
            raise HTTPException(422, "That scan is of a different link.")
        if facts.words > get_settings().max_words:
            raise HTTPException(422, f"This article has {facts.words:,} words; the limit is {get_settings().max_words:,}.")
    # Two people adding the same link at once get one article, not two versions.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(urls[-1]))))
    article = None if body.new_version else _find_submitted(db, body, urls, user)
    existing = article is not None and article.status in ("ready", *WORKING)
    if article is None:
        # Versions are grouped by URL, so a new one takes the URL the others have.
        others = find_versions(db, urls, user)
        article = Article(url=others[0].url if others else url, submitted_by=user.id, max_chapters=body.max_chapters)
        db.add(article)
        db.flush()
    if not existing:
        if scanned and facts and scans.start_from_scan(scanned, article.id):
            scans.record_facts(article, facts)
        _queue_job(db, article, user, body.offline, body.provider, body.max_usd)
    mine = _my_row(db, user, article.id)
    mine.saved_at = mine.saved_at or now()
    if body.queue and mine.queue_position is None:
        _place_in_queue(db, user, article.id, None)
    db.commit()
    return {"article": _article_out(article, user, mine), "existing": existing}


def _kept():
    """SQL: rows of people who have the article in their library or queue."""
    return or_(ListeningProgress.saved_at.is_not(None), ListeningProgress.queue_position.is_not(None))


def _get_article(db: Session, article_id: uuid.UUID, user: User, lock: bool = False) -> Article:
    """An article the user may see: their own, or a shared one that is in
    their library or queue, finished, being made, or has work someone could continue."""
    saved = select(ListeningProgress.article_id).where(ListeningProgress.user_id == user.id, _kept())
    stmt = select(Article).where(Article.id == article_id, or_(
        Article.submitted_by == user.id, worth_showing(),
        and_(Article.max_chapters.is_(None), Article.id.in_(saved))))
    a = db.scalar(stmt.with_for_update() if lock else stmt)
    if a is None:
        raise HTTPException(404, "No such article.")
    return a


@app.get("/api/articles/{article_id}")
def get_article(article_id: uuid.UUID, user: Me, db: DB) -> dict[str, Any]:
    a = _get_article(db, article_id, user)
    progress = db.get(ListeningProgress, (user.id, a.id))
    out = _article_out(a, user, progress)
    out["chapters"] = a.chapters
    job = _latest_job(db, a.id)
    out["job"] = _job_out(job, user)
    if job is not None:
        runner = db.get(User, job.user_id) if job.user_id else None
        out["job"]["by"] = runner.name if runner else None
    out["credits"] = credits(db, [a], user)[a.id]
    versions = [] if a.max_chapters else [a, *(v for v in find_versions(db, [a.url], user) if v.id != a.id)]
    out["all_versions"] = versions_out(db, versions, user)
    out["remaining"] = None
    if a.status in ("failed", "stopped"):
        with store.reading(store.article(a.id)) as work:
            out["remaining"] = scans.estimate_work(db, work, list(saved_keys(db, user)), a.max_chapters)
    db.commit()  # hashes filled in for older versions
    return out


class RetryBody(BaseModel):
    offline: bool | None = None  # None: same as last time
    provider: str | None = None  # None: the one used last
    max_usd: Limit = None


@app.post("/api/articles/{article_id}/retry")
def retry(article_id: uuid.UUID, user: Me, db: DB, body: RetryBody = Body(default_factory=RetryBody)) -> dict[str, Any]:
    """Continue a stopped or failed article, on the key of whoever asks.
    Finished stages and chapters are kept."""
    a = _get_article(db, article_id, user, lock=True)
    if a.status in WORKING:
        raise HTTPException(409, "It's already in the queue.")
    if a.status == "ready":
        raise HTTPException(409, "It's already done.")
    offline = a.offline if body.offline is None else body.offline
    if offline and not a.offline and a.submitted_by != user.id:
        raise HTTPException(403, "Only the person who added it can finish it without AI.")
    _queue_job(db, a, user, offline, body.provider, body.max_usd)
    mine = _my_row(db, user, a.id)
    mine.saved_at = mine.saved_at or now()
    db.commit()
    return _article_out(a, user, mine)


@app.post("/api/articles/{article_id}/cancel", status_code=204)
def cancel(article_id: uuid.UUID, user: Me, db: DB) -> None:
    """Stop the user's own run. What is finished is kept, so it can be continued."""
    a = _get_article(db, article_id, user)
    # Locking the job keeps a worker from claiming it in the meantime.
    job = db.scalar(select(Job).where(Job.article_id == a.id, Job.status.in_(WORKING)).with_for_update())
    if job is None:
        raise HTTPException(409, "It isn't running.")
    if job.user_id != user.id:
        raise HTTPException(403, "Only the person running it can stop it.")
    job.cancel_requested = True
    if job.status == "queued":
        job.status, job.finished_at = "stopped", now()
        a.status = "stopped"
    db.commit()


@app.delete("/api/articles/{article_id}", status_code=204)
def delete_article(article_id: uuid.UUID, user: Me, db: DB) -> None:
    """Whoever submitted an article can take it down (files included), unless
    someone else has it in their library or queue."""
    a = _get_article(db, article_id, user)
    if a.submitted_by != user.id:
        raise HTTPException(403, "Only the person who added it can delete it.")
    if a.status == "running":
        raise HTTPException(409, "Stop it first.")
    helped = db.scalar(select(func.count()).select_from(Job).where(
        Job.article_id == a.id, Job.user_id != user.id, Job.chapters_written > 0))
    if helped:
        raise HTTPException(409, "Someone else paid for part of this, so it can't be deleted. "
                                 "You can still remove it from your library.")
    others = db.scalar(select(func.count()).select_from(ListeningProgress).where(
        ListeningProgress.article_id == a.id, ListeningProgress.user_id != user.id, _kept()))
    if others:
        raise HTTPException(409, "Someone else has this in their library or queue, so it can't be deleted. "
                                 "You can still remove it from yours.")
    store.delete(store.article(a.id))
    db.delete(a)
    db.commit()


@app.get("/api/articles/{article_id}/audio")
def audio(request: Request, article_id: uuid.UUID, user: Me, db: DB) -> Response:
    a = _get_article(db, article_id, user)
    name = "".join(c for c in (a.title or "article") if c.isalnum() or c in " -_")[:80].strip() or "article"
    return store.serve(request, a.id, a.audio_file if a.status == "ready" else None,
                       {"Content-Disposition": f"inline; filename*=UTF-8''{quote(name)}.m4a"})


@app.get("/api/articles/{article_id}/cover")
def cover(request: Request, article_id: uuid.UUID, user: Me, db: DB) -> Response:
    a = _get_article(db, article_id, user)
    return store.serve(request, a.id, a.cover_file, {"Cache-Control": "private, max-age=86400"})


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
        # Unless it was queued again after a finish that is only synced now.
        if p.queued_at is None or at >= p.queued_at:
            _leave_queue(p)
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
        if body.finished:
            _leave_queue(p)
    db.commit()


# --- the listening queue --------------------------------------------------------


def _leave_queue(p: ListeningProgress) -> None:
    p.queue_position = p.queued_at = None


def _place_in_queue(db: Session, user: User, article_id: uuid.UUID, before: uuid.UUID | None) -> None:
    """Add an article to the user's queue, or move it: in front of `before`, or
    to the end if that is None or has left the queue in the meantime."""
    # One change at a time per user, so two devices can't hand out the same position.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"queue:{user.id}"))))
    mine = _my_row(db, user, article_id)
    others = db.scalars(
        select(ListeningProgress)
        .where(ListeningProgress.user_id == user.id, ListeningProgress.queue_position.is_not(None),
               ListeningProgress.article_id != article_id)
        .order_by(ListeningProgress.queue_position)
    ).all()
    at = next((i for i, p in enumerate(others) if p.article_id == before), len(others))
    for i, p in enumerate([*others[:at], mine, *others[at:]]):
        p.queue_position = i
    mine.queued_at = mine.queued_at or now()


@app.get("/api/queue")
def get_queue(user: Me, db: DB) -> list[dict[str, Any]]:
    """What the user wants to listen to, next first. Chapters are included so
    the app can go from one article to the next without asking for anything."""
    rows = db.execute(
        select(Article, ListeningProgress)
        .join(ListeningProgress, ListeningProgress.article_id == Article.id)
        .where(ListeningProgress.user_id == user.id, ListeningProgress.queue_position.is_not(None))
        .order_by(ListeningProgress.queue_position)
    ).all()
    return [
        {**_article_out(a, user, p), "chapters": a.chapters, "queued_at": p.queued_at, "position_at": p.position_at}
        for a, p in rows
    ]


class QueueBody(BaseModel):
    before: uuid.UUID | None = None  # None: at the end


@app.put("/api/queue/{article_id}", status_code=204)
def place_in_queue(article_id: uuid.UUID, body: QueueBody, user: Me, db: DB) -> None:
    """Add an article to the queue or move it. It may still be in the making."""
    a = _get_article(db, article_id, user)
    _place_in_queue(db, user, a.id, body.before)
    db.commit()


@app.delete("/api/queue/{article_id}", status_code=204)
def remove_from_queue(article_id: uuid.UUID, user: Me, db: DB) -> None:
    p = db.get(ListeningProgress, (user.id, article_id))
    if p is not None:
        _leave_queue(p)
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
