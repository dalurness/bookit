"""What an article will cost and how long it will be, before any AI call is made.

The per-word and per-character figures come from real runs on Claude Haiku 5.5
and Sonnet 5.5 (2026-12-23). Other providers count tokens and think differently,
so the service also corrects an estimate by how past ones turned out (see
service/costs.py).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from . import ai_stages
from .chapters import heuristic_complexity, render
from .llm import resolve_model
from .models import Block, Chapter, ChapterPlan, ChapterStats, Triage

CHARS_PER_TOKEN = 2.8  # article text; code and names run denser than plain prose
TOKENS_PER_SPOKEN_WORD = 1.9  # output tokens for each word of script, thinking included
WORDS_PER_MINUTE = 160  # Kokoro at speed 1.0, pauses included
IMAGE_TOKENS = (1800, 200)  # in, out

# A rewrite that comes back too short is run a second time, and models vary in how long they think.
HIGH_FACTOR = 1.6


@dataclass
class Estimate:
    usd: float
    high_usd: float
    audio_seconds: float  # of the chapters counted, finished ones included
    chapters_total: int
    chapters_done: int
    unpriced: list[str] = field(default_factory=list)  # models with no price in the config
    lines: list[tuple[str, str, float]] = field(default_factory=list)  # (what, model, usd)


def content_hash(blocks: list[Block]) -> str:
    """Identifies an article's text, to tell whether a page has changed."""
    return hashlib.sha256(" ".join(render(blocks).split()).encode()).hexdigest()


def spoken_words(s: ChapterStats) -> float:
    """How long a chapter's script will be. Code, tables and demos are described on top of the prose."""
    return s.prose_words * 1.05 + 40 * s.code_blocks + 60 * s.tables + 90 * s.interactive + 40 * s.images


def _tokens(text: str) -> int:
    return max(1, int(len(text) / CHARS_PER_TOKEN))


def estimate(
    chs: list[Chapter],
    config: dict[str, Any],
    provider: str,
    *,
    offline: bool = False,
    max_chapters: int | None = None,
    triage: Triage | None = None,
    done: set[int] = frozenset(),
    images_done: bool = False,
    listing_done: bool = False,
) -> Estimate:
    """The cost of what is left to do.

    Without a triage every chapter counts as narrated, so the real cost is
    usually a little lower: triage skips quizzes and cheat sheets.
    """
    plans = {p.index: p for p in triage.chapters} if triage else {}
    narrate = [c for c in chs if c.index not in plans or plans[c.index].action == "narrate"]
    if max_chapters:
        narrate = narrate[:max_chapters]
    audio = sum(spoken_words(c.stats) for c in narrate) / WORDS_PER_MINUTE * 60
    est = Estimate(0.0, 0.0, audio, len(narrate), sum(c.index in done for c in narrate))
    if offline:
        return est

    prices = config.get("prices", {})

    def add(what: str, stage: str, tin: int, tout: float, cached: int = 0, writes: bool = False) -> None:
        model = resolve_model(config, provider, config["stages"][stage]["model"])
        p = prices.get(model)
        if p is None:
            if not model.startswith("ollama/") and model not in est.unpriced:
                est.unpriced.append(model)
            est.lines.append((what, model, 0.0))
            return
        cache_price = p.get("cache_write" if writes else "cache_read", p["input"])
        est.lines.append((what, model, (tin * p["input"] + tout * p["output"] + cached * cache_price) / 1e6))

    if triage is None:
        add("triage", "triage", _tokens(ai_stages.TRIAGE_SYSTEM) + 175 * len(chs), 45 * len(chs))
    if not images_done:
        n = len({b.src for c in narrate for b in c.blocks if b.kind == "image" and (b.src or "").startswith("http")})
        if n:
            add(f"{n} images", "describe_image", n * IMAGE_TOKENS[0], n * IMAGE_TOKENS[1])

    system = _tokens(ai_stages.ADAPT_SYSTEM) + 12 * len(narrate)
    routes_seen: set[str] = set()
    for ch in narrate:
        if ch.index in done:
            continue
        plan: ChapterPlan | None = plans.get(ch.index)
        route = "adapt_dense" if (plan.complexity if plan else heuristic_complexity(ch)) == "dense" else "adapt_plain"
        add(
            f"chapter {ch.index}: {ch.title}", route, _tokens(render(ch.blocks)) + 250,
            spoken_words(ch.stats) * TOKENS_PER_SPOKEN_WORD, cached=system, writes=route not in routes_seen,
        )
        routes_seen.add(route)
    if not listing_done:
        add("listing", "listing", 2500, 200)

    est.usd = sum(usd for _, _, usd in est.lines)
    est.high_usd = est.usd * HIGH_FACTOR
    return est
