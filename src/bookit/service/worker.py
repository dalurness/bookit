"""The pipeline worker.

The jobs table is the queue. A worker claims the oldest queued job with
SELECT ... FOR UPDATE SKIP LOCKED, so several workers can run side by side.
Each job runs the same pipeline as the command line, in the article's own work
directory, so a retried job resumes from the first unfinished stage.

AI stages use the submitting user's Anthropic key, decrypted only for the
length of the job and never logged.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import threading
import time
import traceback
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select, update

from ..pipeline import NotAnArticle, Options, run
from ..tts import HttpSpeech, Voice
from . import crypto
from .db import Article, Job, User, now, session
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
            if job.attempts >= MAX_ATTEMPTS:
                job.status, job.error, job.finished_at = "failed", "The worker stopped during this job too many times.", now()
                db.execute(update(Article).where(Article.id == job.article_id).values(status="failed"))
            else:
                job.status = "queued"
                db.execute(update(Article).where(Article.id == job.article_id).values(status="queued"))
        db.commit()
        return len(stale)


class JobReporter:
    """Writes stage changes and log lines to the job row as the pipeline runs."""

    def __init__(self, job_id: uuid.UUID, work: Path):
        self.job_id = job_id
        self.work = work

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
            db.commit()
        log.info("job %s: %s", self.job_id, msg)

    def log(self, msg: str) -> None:
        self._append(msg)

    def stage(self, name: str) -> None:
        if name == "triage":
            self._check_length()
        self._append(f"stage: {name}", stage=name)

    def _check_length(self) -> None:
        limit = get_settings().max_words
        chapters = json.loads((self.work / "chapters.json").read_text())
        words = sum(c["stats"]["words"] for c in chapters)
        if words > limit:
            raise JobFailed(f"This article has {words:,} words; the limit is {limit:,}.")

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


def process(job_id: uuid.UUID, voice: Voice | None = None) -> None:
    s = get_settings()
    with session() as db:
        job = db.get(Job, job_id)
        article = db.get(Article, job.article_id)
        user = db.get(User, job.user_id) if job.user_id else None
        offline = bool(job.options.get("offline"))
        max_chapters = job.options.get("max_chapters")
        url, article_id = article.url, article.id
        api_key = None
        if not offline:
            if user is None or user.anthropic_key_enc is None:
                _finish(job_id, "failed", "There's no Anthropic API key saved for the person who submitted this.")
                return
            api_key = crypto.decrypt(user.anthropic_key_enc, str(user.id))

    work = s.work_root / str(article_id)
    reporter = JobReporter(job_id, work)
    try:
        with Heartbeat(reporter):
            out = run(Options(
                source=url,
                work_root=s.work_root,
                work_dir=work,
                offline=offline,
                config_path=s.config_path,
                voice=voice or _voice(),
                max_chapters=max_chapters,
                api_key=api_key,
                log=reporter.log,
                on_stage=reporter.stage,
            ))
        _register(article_id, work, Path(out))
        _finish(job_id, "done", None, work)
    except (NotAnArticle, JobFailed) as e:
        _finish(job_id, "failed", str(e), work)
    except Exception as e:  # noqa: BLE001 - every failure is reported on the job
        log.error("job %s failed:\n%s", job_id, traceback.format_exc())
        _finish(job_id, "failed", _describe(e), work)
    finally:
        api_key = None


def _describe(e: Exception) -> str:
    import anthropic

    if isinstance(e, anthropic.AuthenticationError):
        return "Anthropic rejected the API key. Check it in Settings, then retry."
    if isinstance(e, anthropic.PermissionDeniedError):
        return f"Anthropic refused the request (403): {e.message}"
    if isinstance(e, anthropic.RateLimitError):
        return "Anthropic rate limit or spending limit reached. Retry later."
    if isinstance(e, anthropic.APIStatusError):
        return f"Anthropic error {e.status_code}: {e.message}"
    if isinstance(e, anthropic.APIConnectionError):
        return "Couldn't reach Anthropic. Retry later."
    return f"{type(e).__name__}: {e}"


def _cost(work: Path | None) -> float:
    if work and (work / "costs.json").exists():
        return float(json.loads((work / "costs.json").read_text()).get("total_usd", 0.0))
    return 0.0


def _finish(job_id: uuid.UUID, status: str, error: str | None, work: Path | None = None) -> None:
    with session() as db:
        job = db.get(Job, job_id)
        job.status, job.error, job.finished_at = status, error, now()
        job.cost_usd = _cost(work)
        if error:
            job.log = [*job.log, {"t": now().isoformat(timespec="seconds"), "msg": f"failed: {error}"}][-200:]
        if status == "failed":
            db.execute(update(Article).where(Article.id == job.article_id).values(status="failed"))
        db.commit()


def _register(article_id: uuid.UUID, work: Path, audio: Path) -> None:
    manifest = json.loads((work / "manifest.json").read_text())
    meta, listing = manifest["metadata"], manifest["listing"]
    cover = next((p.name for p in (work / "cover.jpg", work / "cover.png") if p.exists()), None)
    with session() as db:
        a = db.get(Article, article_id)
        a.status = "ready"
        a.final_url = manifest["url"]
        a.title, a.author, a.site_name = meta["title"], meta["author"], meta["site_name"]
        a.published = meta["date"]
        a.blurb, a.tags = listing["blurb"], listing["tags"]
        a.duration_seconds = manifest["duration_seconds"]
        a.chapters = manifest["chapters"]
        a.models = manifest["models"]
        a.cost_usd = manifest["cost_usd"]
        a.audio_file = audio.name
        a.audio_bytes = audio.stat().st_size
        a.cover_file = cover
        db.commit()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    stopping = threading.Event()

    def stop(*_):
        log.info("stopping after the current job")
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
        process(job_id)
