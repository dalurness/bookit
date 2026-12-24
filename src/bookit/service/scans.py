"""Scanning a page before anything is spent on it, and estimating what work costs.

A scan fetches the page, extracts the article and splits it into chapters,
without AI. Its files are kept for a day, so submitting narrates exactly the
text that was measured and doesn't fetch the page again.
"""

from __future__ import annotations

import json
import shutil
import statistics
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..estimate import content_hash, estimate
from ..fetch import FetchError
from ..llm import load_config
from ..models import Chapter, Extracted, Metadata, Triage
from ..pipeline import Options, run
from . import store
from .db import Article, Job, User
from .settings import get_settings

KEEP_SECONDS = 24 * 3600
MAX_KEPT = 100  # per user
FILES = ("source.html", "source.json", "extracted.json", "chapters.json")


class ScanError(Exception):
    """A page that can't be scanned, with a reason to show the user."""


@dataclass
class Facts:
    """What a work directory says about its article."""

    url: str
    meta: Metadata
    chapters: list[Chapter]
    content_hash: str

    @property
    def words(self) -> int:
        return sum(c.stats.words for c in self.chapters)


def read_facts(work: Path) -> Facts | None:
    if not all((work / f).exists() for f in FILES):
        return None
    ex = Extracted.model_validate_json((work / "extracted.json").read_text())
    return Facts(
        url=json.loads((work / "source.json").read_text())["url"],
        meta=ex.metadata,
        chapters=[Chapter.model_validate(c) for c in json.loads((work / "chapters.json").read_text())],
        content_hash=content_hash(ex.blocks),
    )


def record_facts(a: Article, f: Facts) -> None:
    a.final_url = f.url
    a.title, a.author, a.site_name, a.published = f.meta.title, f.meta.author, f.meta.site_name, f.meta.date
    a.words, a.content_hash = f.words, f.content_hash


# --- scans --------------------------------------------------------------------


def scan_place(user: User, scan_id: uuid.UUID) -> str:
    return f"scans/{user.id}/{scan_id}"


def scan(user: User, url: str) -> uuid.UUID:
    if store.scans_of(user.id, KEEP_SECONDS) >= MAX_KEPT:
        raise ScanError("You've scanned a lot of pages today. Try again tomorrow.")
    scan_id = uuid.uuid4()
    place = store.Work(scan_place(user, scan_id))
    place.open()
    work = place.path
    try:
        run(Options(source=url, work_root=work.parent, work_dir=work, offline=True, stop_after="chapters", log=lambda m: None))
        (work / "url.txt").write_text(url)
        place.save()
    except httpx.HTTPStatusError as e:
        raise ScanError(f"That site answered {e.response.status_code}, so the page can't be read from here.") from e
    except httpx.HTTPError as e:
        raise ScanError("That page couldn't be opened. Check the link, or try again later.") from e
    except (FetchError, ValueError) as e:
        raise ScanError(f"No article could be read from that page: {e}") from e
    finally:
        if not (work / "chapters.json").exists():
            shutil.rmtree(work, ignore_errors=True)
        place.close()
    return scan_id


def scan_urls(work: Path, facts: Facts) -> list[str]:
    """The link as it was entered and where it led, if that differs."""
    return list(dict.fromkeys([(work / "url.txt").read_text(), facts.url]))


def start_from_scan(scan: Path, article_id: uuid.UUID) -> bool:
    """Give an article the scanned text. False if it already has its own."""
    place = store.Work(store.article(article_id))
    place.open()
    try:
        if (place.path / "chapters.json").exists():
            return False
        place.path.mkdir(parents=True, exist_ok=True)
        for name in FILES:
            shutil.copy2(scan / name, place.path / name)
        place.save()
        return True
    finally:
        place.close()


# --- estimates ------------------------------------------------------------------


def _correction(db: Session, provider: str) -> float:
    """How this provider's finished jobs compared with their estimates: the median of the last 20."""
    rows = db.execute(
        select(Job.cost_usd, Job.options["estimate_usd"].as_float())
        .where(Job.status == "done", Job.cost_usd > 0, Job.options["provider"].astext == provider,
               Job.options["estimate_usd"].as_float() > 0)
        .order_by(Job.finished_at.desc()).limit(20)
    ).all()
    if len(rows) < 3:
        return 1.0
    return min(3.0, max(0.3, statistics.median(cost / est for cost, est in rows)))


def adapted_chapters(work: Path) -> list[dict[str, Any]]:
    return [json.loads(p.read_text()) for p in sorted((work / "adapted").glob("*.json"))]


def estimate_work(
    db: Session, work: Path, providers: list[str], max_chapters: int | None = None, facts: Facts | None = None
) -> dict[str, Any] | None:
    """What it would take each provider to finish the work in this directory."""
    facts = facts or read_facts(work)
    if facts is None:
        return None
    config = load_config(get_settings().config_path)
    triage = work / "triage.json"
    how: dict[str, Any] = dict(
        max_chapters=max_chapters,
        triage=Triage.model_validate_json(triage.read_text()) if triage.exists() else None,
        done={c["index"] for c in adapted_chapters(work)},
        images_done=(work / "images.json").exists(),
        listing_done=(work / "listing.json").exists(),
    )
    size = estimate(facts.chapters, config, "", offline=True, **how)
    costs = []
    for p in providers:
        e = estimate(facts.chapters, config, p, **how)
        k = _correction(db, p)
        costs.append({
            "provider": p,
            "usd": round(e.usd * k, 4),
            "high_usd": round(e.high_usd * k, 4),
            "raw_usd": e.usd,
            "priced": not e.unpriced,
        })
    return {
        "chapters_total": size.chapters_total,
        "chapters_done": size.chapters_done,
        "audio_seconds": round(size.audio_seconds),
        "costs": costs,
    }
