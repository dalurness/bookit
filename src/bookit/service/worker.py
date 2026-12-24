"""The pipeline worker.

The jobs table is the queue. A worker claims the oldest queued job with
SELECT ... FOR UPDATE SKIP LOCKED, so several workers can run side by side.
Each job runs the same pipeline as the command line, in the article's own work
directory, so a retried job resumes from the first unfinished stage.

AI stages use the submitting user's key for the AI provider they chose,
decrypted only for the length of the job and never logged.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import socket
import threading
import time
import traceback
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select, update

from ..llm import BudgetExceeded, load_config
from ..pipeline import Cancelled, NotAnArticle, Options, run
from ..providers import DEFAULT_PROVIDER, PROVIDERS, ProviderError
from ..tts import HttpSpeech, Voice
from . import crypto, store
from .db import Article, Job, ProviderKey, now, session
from .scans import adapted_chapters, read_facts, record_facts
from .settings import get_settings

log = logging.getLogger("bookit.worker")

POLL_SECONDS = 2.0
STALE_AFTER = timedelta(minutes=10)  # a running job with no heartbeat this long is requeued
MAX_ATTEMPTS = 3


class JobFailed(Exception):
    """A failure worth showing the user as is."""


def claim(worker_id: str) -> uuid.UUID | None:
    with session() as db:
        job = db.scalar(
            select(Job).where(Job.status == "queued").order_by(Job.created_at)
            .limit(1).with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        job.status, job.worker, job.attempts = "running", worker_id, job.attempts + 1
        job.started_at = job.heartbeat_at = now()
        job.error = None
        db.execute(update(Article).where(Article.id == job.article_id).values(status="running"))
        db.commit()
        return job.id


def requeue_stale() -> int:
    """Jobs whose worker died mid-run go back in the queue (or fail after MAX_ATTEMPTS)."""
    with session() as db:
        stale = db.scalars(
            select(Job).where(Job.status == "running", Job.heartbeat_at < now() - STALE_AFTER)
            .with_for_update(skip_locked=True)
        ).all()
        for job in stale:
            if job.cancel_requested:
                job.status, job.finished_at = "stopped", now()
                db.execute(update(Article).where(Article.id == job.article_id).values(status="stopped"))
            elif job.attempts >= MAX_ATTEMPTS:
                job.status, job.error, job.finished_at = "failed", "The worker stopped during this job too many times.", now()
                db.execute(update(Article).where(Article.id == job.article_id).values(status="failed"))
            else:
                job.status = "queued"
                db.execute(update(Article).where(Article.id == job.article_id).values(status="queued"))
        db.commit()
        return len(stale)


class ShuttingDown(Exception):
    """The worker has been told to exit; the job goes back in the queue."""


class JobReporter:
    """Writes stage changes and log lines to the job row as the pipeline runs."""

    def __init__(self, job_id: uuid.UUID, place: store.Work, stopping: threading.Event | None = None):
        self.stopping = stopping
        self.job_id = job_id
        self.place = place
        self._stage = ""
        self._checked = 0.0

    def _append(self, msg: str, stage: str | None = None) -> None:
        entry = {"t": now().isoformat(timespec="seconds"), "msg": msg}
        with session() as db:
            job = db.get(Job, self.job_id)
            if job is None:
                return
            job.log = [*job.log, entry][-200:]
            job.heartbeat_at = now()
            if stage:
                job.stage = stage
                job.progress = {}
            db.commit()
        log.info("job %s: %s", self.job_id, msg)

    def log(self, msg: str) -> None:
        self._append(msg)

    def stage(self, name: str) -> None:
        self.place.try_save()
        self._stage = name
        if name == "triage":
            self._record_facts()
        self._append(f"stage: {name}", stage=name)

    def progress(self, done: int, total: int, usd: float) -> None:
        self.place.try_save()  # the chapter or image just finished
        with session() as db:
            job = db.get(Job, self.job_id)
            if job is None:
                return
            job.progress = {"done": done, "total": total}
            job.cost_usd = usd
            job.heartbeat_at = now()
            if self._stage == "adapt":
                db.execute(update(Article).where(Article.id == job.article_id).values(chapters_done=done, chapters_total=total))
            db.commit()

    def check(self) -> None:
        """Stop if the worker is exiting or the user asked to. Looks at most once a second."""
        if self.stopping is not None and self.stopping.is_set():
            raise ShuttingDown
        if time.monotonic() - self._checked < 1.0:
            return
        self._checked = time.monotonic()
        with session() as db:
            if db.scalar(select(Job.cancel_requested).where(Job.id == self.job_id)) is not False:
                raise Cancelled  # asked to stop, or the article was deleted

    def _record_facts(self) -> None:
        """The page has been read: keep its details, so unfinished work can be told apart."""
        facts = read_facts(self.place.path)
        with session() as db:
            a = db.get(Article, db.get(Job, self.job_id).article_id)
            record_facts(a, facts)
            db.commit()
        limit = get_settings().max_words
        if facts.words > limit:
            raise JobFailed(f"This article has {facts.words:,} words; the limit is {limit:,}.")

    def beat(self) -> None:
        with session() as db:
            db.execute(update(Job).where(Job.id == self.job_id).values(heartbeat_at=now()))
            db.commit()


class Heartbeat:
    """Keeps a job's heartbeat fresh during long silent steps (a slow speech chapter)."""

    def __init__(self, reporter: JobReporter, every: float = 60.0):
        self.reporter, self.every = reporter, every
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self.every):
            try:
                self.reporter.beat()
            except Exception:  # noqa: BLE001 - a missed beat is not fatal
                log.warning("heartbeat failed", exc_info=True)

    def __enter__(self) -> "Heartbeat":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()


_local_voice: Voice | None = None


def _voice() -> Voice:
    """BOOKIT_TTS_URL=local runs Kokoro in this process (needs the local-tts extra)."""
    global _local_voice
    s = get_settings()
    if s.tts_url == "local":
        if _local_voice is None:
            from ..tts import LocalKokoro

            _local_voice = LocalKokoro(s.voice, s.speed)
        return _local_voice
    return HttpSpeech(s.tts_url, s.voice, s.speed)


def process(job_id: uuid.UUID, voice: Voice | None = None, stopping: threading.Event | None = None) -> None:
    s = get_settings()
    with session() as db:
        job = db.get(Job, job_id)
        article = db.get(Article, job.article_id)
        offline = bool(job.options.get("offline"))
        max_chapters = job.options.get("max_chapters")
        url, article_id = article.url, article.id
        provider = job.options.get("provider") or DEFAULT_PROVIDER
        max_usd = job.options.get("max_usd") or load_config(s.config_path)["budget"]["max_usd_per_article"]
        api_key = None
        if not offline:
            saved = db.get(ProviderKey, (job.user_id, provider)) if job.user_id else None
            if saved is None:
                label = PROVIDERS[provider].label if provider in PROVIDERS else provider
                _finish(job_id, "failed", f"There's no {label} API key saved for the person who submitted this.")
                return
            api_key = crypto.decrypt(saved.key_enc, str(job.user_id), provider)

    place = store.Work(store.article(article_id))
    work = place.path
    reporter = JobReporter(job_id, place, stopping)

    def finish(status: str, error: str | None) -> None:
        # Saved first: once the status says so, someone may continue it elsewhere.
        place.try_save(attempts=5)
        _finish(job_id, status, error, work if place.ready else None)

    try:
        with Heartbeat(reporter):
            place.open()
            out = run(Options(
                source=url,
                work_root=s.work_root,
                work_dir=work,
                offline=offline,
                config_path=s.config_path,
                voice=voice or _voice(),
                max_chapters=max_chapters,
                provider=provider,
                api_key=api_key,
                log=reporter.log,
                on_stage=reporter.stage,
                on_progress=reporter.progress,
                check=reporter.check,
                run_id=str(job_id),
                max_usd=max_usd,
            ))
        audio = Path(out)
        cover = next((p for p in (work / "cover.jpg", work / "cover.png") if p.exists()), None)
        in_bucket = store.keep(article_id, *filter(None, (audio, cover)))
        _register(article_id, work, audio, cover)
        # Uncompressed speech, about ten times the size of the finished audio.
        shutil.rmtree(work / "audio", ignore_errors=True)
        if in_bucket:
            audio.unlink()
        finish("done", None)
    except ShuttingDown:
        place.try_save(attempts=5)
        _put_back(job_id, work)
    except Cancelled:
        finish("stopped", None)
    except BudgetExceeded:
        finish("stopped", f"Stopped at the ${max_usd:.2f} spending limit. The work so far is kept.")
    except (NotAnArticle, JobFailed) as e:
        finish("failed", str(e))
    except Exception as e:  # noqa: BLE001 - every failure is reported on the job
        log.error("job %s failed:\n%s", job_id, traceback.format_exc())
        finish("failed", _describe(e))
    finally:
        api_key = None
        place.close()


def _describe(e: Exception) -> str:
    if isinstance(e, ProviderError):
        return f"{e} Check it in Settings, then retry." if e.kind == "auth" else str(e)
    return f"{type(e).__name__}: {e}"


def _account(job: Job, article: Article, work: Path) -> None:
    """Record what the job itself did, and where that leaves the article."""
    run_id = str(job.id)
    if (work / "costs.json").exists():
        calls = json.loads((work / "costs.json").read_text())["calls"]
        job.cost_usd = sum(c["usd"] for c in calls if c.get("by") == run_id)
        article.cost_usd = sum(c["usd"] for c in calls)
    chapters = adapted_chapters(work)
    job.chapters_written = sum(c.get("by") == run_id for c in chapters)
    article.chapters_done = len(chapters)


def _finish(job_id: uuid.UUID, status: str, error: str | None, work: Path | None = None) -> None:
    with session() as db:
        job = db.get(Job, job_id)
        if job is None:  # deleted while it ran
            return
        article = db.get(Article, job.article_id)
        job.status, job.error, job.finished_at = status, error, now()
        if work:
            _account(job, article, work)
        if status != "done":
            job.log = [*job.log, {"t": now().isoformat(timespec="seconds"), "msg": f"{status}: {error}" if error else status}][-200:]
            article.status = status
        db.commit()


def _put_back(job_id: uuid.UUID, work: Path) -> None:
    """The next worker carries on from the last finished chapter."""
    with session() as db:
        job = db.get(Job, job_id, with_for_update=True)
        if job is None:
            return
        article = db.get(Article, job.article_id)
        job.status = article.status = "stopped" if job.cancel_requested else "queued"
        job.attempts -= 1  # not the job's fault
        _account(job, article, work)
        db.commit()
    log.info("job %s put back in the queue", job_id)


def _register(article_id: uuid.UUID, work: Path, audio: Path, cover: Path | None) -> None:
    manifest = json.loads((work / "manifest.json").read_text())
    meta, listing = manifest["metadata"], manifest["listing"]
    with session() as db:
        a = db.get(Article, article_id)
        a.status = "ready"
        a.final_url = manifest["url"]
        a.title, a.author, a.site_name = meta["title"], meta["author"], meta["site_name"]
        a.published = meta["date"]
        a.blurb, a.tags = listing["blurb"], listing["tags"]
        a.duration_seconds = manifest["duration_seconds"]
        a.chapters = manifest["chapters"]
        # Part of it may have been read without AI after the rest was rewritten.
        a.models = [m for m in manifest["models"] if m != "offline"]
        a.offline = not a.models
        a.cost_usd = manifest["cost_usd"]
        a.audio_file = audio.name
        a.audio_bytes = audio.stat().st_size
        a.cover_file = cover.name if cover else None
        db.commit()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    stopping = threading.Event()

    def stop(*_):
        log.info("stopping at the next safe point")
        stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("worker %s ready; speech server %s", worker_id, get_settings().tts_url)
    last_sweep = 0.0
    while not stopping.is_set():
        try:
            if time.monotonic() - last_sweep > 60:
                if n := requeue_stale():
                    log.info("requeued %d stale jobs", n)
                last_sweep = time.monotonic()
            job_id = claim(worker_id)
        except Exception as e:  # noqa: BLE001 - the database may still be starting or migrating
            log.warning("can't read the queue yet: %s", e)
            stopping.wait(5)
            continue
        if job_id is None:
            stopping.wait(POLL_SECONDS)
            continue
        log.info("job %s claimed", job_id)
        process(job_id, stopping=stopping)
