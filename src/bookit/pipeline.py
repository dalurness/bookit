"""The article-to-audiobook pipeline, one stage at a time.

Every stage writes its output into the article's work directory and is skipped
on the next run if that output exists, so prompts and voices can be tuned by
re-running only the later stages (see --redo).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx
import numpy as np

from . import ai_stages, chapters as chapters_mod, speech
from .extract import extract
from .fetch import FetchError, fetch, get_public, normalize_url
from .llm import Call, Ledger, Router, load_config, resolve_model
from .models import AdaptedChapter, Chapter, Extracted, ListingInfo, Triage
from .package import build_m4a
from .providers import DEFAULT_PROVIDER, ProviderError
from .tts import SAMPLE_RATE, Voice, silence, write_wav

STAGES = ["fetch", "extract", "chapters", "triage", "images", "adapt", "listing", "speech", "package"]

# What each stage leaves in the work directory.
_OUTPUTS = {
    "fetch": ["source.html", "source.json"],
    "extract": ["extracted.json"],
    "chapters": ["chapters.json"],
    "triage": ["triage.json"],
    "images": ["images.json"],
    "adapt": ["adapted"],
    "listing": ["listing.json"],
    "speech": ["audio"],
    "package": ["manifest.json", "concat.txt", "chapters.ffmeta", "cover.jpg", "cover.png"],
}


@dataclass
class Options:
    source: str  # URL, or a path to a saved HTML file
    work_root: Path
    url: str | None = None  # the article's URL when source is a file
    offline: bool = False  # no AI: read prose as is
    config_path: Path | None = None
    voice: Voice | None = None
    redo: str | None = None
    stop_after: str | None = None
    max_chapters: int | None = None
    estimate: bool = False  # print the expected AI cost after splitting, then stop
    provider: str = DEFAULT_PROVIDER  # which AI provider runs the AI stages
    api_key: str | None = None  # that provider's key for this run; None uses the environment
    work_dir: Path | None = None  # use this directory instead of work_root/<slug>
    log: Callable[[str], None] = field(default=lambda msg: print(msg, flush=True))
    on_stage: Callable[[str], None] = field(default=lambda stage: None)  # called as each stage starts


class NotAnArticle(Exception):
    """Triage decided the page is not something worth narrating."""


def slug_for(url: str) -> str:
    path = re.sub(r"[^a-z0-9]+", "-", url.lower().split("://", 1)[-1]).strip("-")[:60]
    return f"{path}-{hashlib.sha1(url.encode()).hexdigest()[:8]}"


def _clear_from(work: Path, stage: str) -> None:
    for s in STAGES[STAGES.index(stage) :]:
        for name in _OUTPUTS[s]:
            p = work / name
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                p.unlink()


def run(opts: Options) -> Path:
    is_file = Path(opts.source).exists()
    if is_file:
        url = normalize_url(opts.url) if opts.url else "file://" + str(Path(opts.source).resolve())
    else:
        url = normalize_url(opts.source)
    work = opts.work_dir or opts.work_root / slug_for(url)
    _log, stage = opts.log, opts.on_stage
    work.mkdir(parents=True, exist_ok=True)
    if opts.redo:
        _clear_from(work, opts.redo)

    config = load_config(opts.config_path)
    ledger = Ledger(budget_usd=config["budget"]["max_usd_per_article"])
    costs_path = work / "costs.json"
    if costs_path.exists():
        ledger.calls = [Call(**c) for c in json.loads(costs_path.read_text())["calls"]]
    router = Router(config, ledger, opts.provider, api_key=opts.api_key)

    def done(stage: str) -> bool:
        if opts.stop_after and STAGES.index(stage) >= STAGES.index(opts.stop_after):
            ledger.save(costs_path)
            _log(f"stopped after {opts.stop_after}; work directory: {work}")
            return True
        return False

    # 1. fetch
    stage("fetch")
    if not (work / "source.html").exists():
        if is_file:
            html, final_url = Path(opts.source).read_text(), url
        else:
            _log(f"fetching {url}")
            final_url, html = fetch(url)
        (work / "source.html").write_text(html)
        (work / "source.json").write_text(json.dumps({"url": final_url}))
    html = (work / "source.html").read_text()
    final_url = json.loads((work / "source.json").read_text())["url"]
    if done("fetch"):
        return work

    # 2. extract
    stage("extract")
    if not (work / "extracted.json").exists():
        _log("extracting the article")
        (work / "extracted.json").write_text(extract(html, final_url).model_dump_json(indent=2))
    ex = Extracted.model_validate_json((work / "extracted.json").read_text())
    meta = ex.metadata
    if done("extract"):
        return work

    # 3. chapters
    stage("chapters")
    if not (work / "chapters.json").exists():
        chs = chapters_mod.split(ex.blocks, meta.title)
        (work / "chapters.json").write_text(json.dumps([c.model_dump() for c in chs], indent=2))
    chs = [Chapter.model_validate(c) for c in json.loads((work / "chapters.json").read_text())]
    _log(f"{len(chs)} chapters, {sum(c.stats.words for c in chs):,} words: {meta.title!r} by {meta.author or 'unknown'}")
    if opts.estimate:
        print_estimate(chs, config, opts.provider)
        return work
    if done("chapters"):
        return work

    # 4. triage
    stage("triage")
    if not (work / "triage.json").exists():
        if opts.offline:
            tri = ai_stages.heuristic_triage(chs)
        else:
            _log("triage")
            tri = ai_stages.triage(router, meta, chs)
            ledger.save(costs_path)
        (work / "triage.json").write_text(tri.model_dump_json(indent=2))
    tri = Triage.model_validate_json((work / "triage.json").read_text())
    if not tri.is_article:
        raise NotAnArticle(f"triage says this is not an article: {tri.notes}")
    plan = {p.index: p for p in tri.chapters}
    narrate = [c for c in chs if plan[c.index].action == "narrate"]
    if opts.max_chapters:
        narrate = narrate[: opts.max_chapters]
    skipped = [f"{c.title} ({plan[c.index].reason})" for c in chs if plan[c.index].action == "skip"]
    if skipped:
        _log("skipping: " + "; ".join(skipped))
    if done("triage"):
        return work

    # 5. image descriptions
    stage("images")
    if not (work / "images.json").exists():
        descriptions: dict[str, str] = {}
        if not opts.offline:
            for ch in narrate:
                for i, b in enumerate(ch.blocks):
                    if b.kind == "image" and b.src and b.src.startswith("http") and b.src not in descriptions:
                        _log(f"describing image {b.src}")
                        try:
                            desc = ai_stages.describe_image(router, b, ai_stages.nearby_text(ch.blocks, i))
                        except (ProviderError, FetchError, httpx.HTTPError) as e:
                            # Providers accept different image types. One they can't
                            # use costs its description, not the whole article.
                            if isinstance(e, ProviderError) and e.kind != "request":
                                raise
                            _log(f"skipping that image: {e}")
                            continue
                        if desc:
                            descriptions[b.src] = desc
            ledger.save(costs_path)
        (work / "images.json").write_text(json.dumps(descriptions, indent=2))
    descriptions = json.loads((work / "images.json").read_text())
    if done("images"):
        return work

    # 6. the listening rewrite
    stage("adapt")
    adapted_dir = work / "adapted"
    adapted_dir.mkdir(exist_ok=True)
    min_ratio = config["adapt"]["min_length_ratio"]
    titles = [c.title for c in narrate]
    adapted: list[AdaptedChapter] = []
    previous_tail = ""
    for ch in narrate:
        path = adapted_dir / f"{ch.index:03d}.json"
        if not path.exists():
            if opts.offline:
                a = ai_stages.offline_adapt(ch)
            else:
                cx = plan[ch.index].complexity
                _log(f"adapting chapter {ch.index} ({cx}): {ch.title}")
                a = ai_stages.adapt_chapter(router, meta, titles, ch, cx, previous_tail, descriptions, min_ratio)
                ledger.save(costs_path)
            path.write_text(a.model_dump_json(indent=2))
        a = AdaptedChapter.model_validate_json(path.read_text())
        adapted.append(a)
        previous_tail = a.text[-600:]
    (adapted_dir / "script.txt").write_text("\n\n".join(f"## {a.title}\n\n{a.text}" for a in adapted))
    if done("adapt"):
        return work

    # 7. library listing
    stage("listing")
    if not (work / "listing.json").exists():
        if opts.offline:
            info = ListingInfo(blurb=meta.description, tags=[])
        else:
            _log("writing the library listing")
            info = ai_stages.listing(router, meta, narrate)
            ledger.save(costs_path)
        (work / "listing.json").write_text(info.model_dump_json(indent=2))
    info = ListingInfo.model_validate_json((work / "listing.json").read_text())
    if done("listing"):
        return work

    # 8. speech
    stage("speech")
    if opts.voice is None:
        raise ValueError("no voice configured: pass --tts local or --tts http --tts-url ...")
    audio_dir = work / "audio"
    audio_dir.mkdir(exist_ok=True)
    parts: list[tuple[str, Path]] = []
    intro_path = audio_dir / "000-intro.wav"
    if not intro_path.exists():
        write_wav(intro_path, np.concatenate([opts.voice.speak(speech.intro(meta.title, meta.author, meta.site_name)), silence(1.0)]))
    parts.append((meta.title or "Opening", intro_path))
    for n, a in enumerate(adapted, start=1):
        path = audio_dir / f"{a.index + 1:03d}.wav"
        sections_path = path.with_suffix(".sections.json")
        if not path.exists():
            # Headings are not read aloud: chapter titles and sub-headings
            # become chapter markers and jump points in the player instead.
            _log(f"speaking chapter {n}/{len(adapted)}: {a.title}")
            pieces: list[np.ndarray] = []
            sections: list[dict] = []
            samples = 0
            for kind, value in speech.segments(a.text):
                if kind == "section":
                    sections.append({"title": value, "offset": round(samples / SAMPLE_RATE, 2)})
                    continue
                for chunk in (opts.voice.speak(value), silence(0.45)):
                    pieces.append(chunk)
                    samples += len(chunk)
            pieces.append(silence(1.0))
            write_wav(path, np.concatenate(pieces))
            sections_path.write_text(json.dumps(sections, indent=2))
        parts.append((a.title, path))
    if done("speech"):
        return work

    # 9. package
    stage("package")
    cover = _download_cover(meta.image, work, _log)
    offsets: list[tuple[str, float, float]] = []
    nested: list[dict] = []
    t = 0.0
    for title, path in parts:
        seconds = path.stat().st_size / 2 / SAMPLE_RATE  # 16-bit mono, header is negligible
        offsets.append((title, t, t + seconds))
        sections_path = path.with_suffix(".sections.json")
        subs = json.loads(sections_path.read_text()) if sections_path.exists() else []
        nested.append({
            "title": title,
            "start": round(t, 2),
            "end": round(t + seconds, 2),
            "sections": [{"title": x["title"], "start": round(t + x["offset"], 2)} for x in subs],
        })
        t += seconds
    out = work / f"{slug_for(final_url)}.m4a"
    _log("packaging")
    build_m4a(
        [p for _, p in parts],
        offsets,
        out,
        tags={"title": meta.title, "artist": meta.author, "album": meta.site_name, "date": meta.date,
              "comment": f"Narrated from {final_url}", "genre": "Audiobook"},
        cover=cover,
    )
    manifest = {
        "url": final_url,
        "metadata": meta.model_dump(),
        "listing": info.model_dump(),
        "audio": out.name,
        "duration_seconds": round(t, 2),
        "chapters": nested,
        "models": sorted({a.model for a in adapted}),
        "cost_usd": round(ledger.spent, 4),
    }
    (work / "manifest.json").write_text(json.dumps(manifest, indent=2))
    ledger.save(costs_path)
    _log(f"done: {out} ({t / 60:.1f} min, AI cost ${ledger.spent:.4f})")
    return out


def _tokens(text: str) -> int:
    # About 4 characters a token for English prose; code runs denser.
    return max(1, len(text) // 4)


def print_estimate(chs: list[Chapter], config: dict, provider: str = DEFAULT_PROVIDER) -> None:
    """Rough AI cost from text length, before any call is made.

    Assumes every chapter is narrated and routed by the code/table heuristic;
    triage can move chapters between the two routes or skip them.
    """
    prices = config.get("prices", {})

    def model_for(stage: str) -> str:
        return resolve_model(config, provider, config["stages"][stage]["model"])

    def usd(model: str, tin: int, tout: int) -> float:
        p = prices.get(model)
        return (tin * p["input"] + tout * p["output"]) / 1e6 if p else 0.0

    system = _tokens(ai_stages.ADAPT_SYSTEM) + 25 * len(chs)
    rows = []
    total = 0.0
    tri = model_for("triage")
    cost = usd(tri, _tokens(ai_stages.TRIAGE_SYSTEM) + 110 * len(chs), 40 * len(chs))
    rows.append(("triage", tri, cost))
    total += cost
    for ch in chs:
        route = "adapt_dense" if chapters_mod.heuristic_complexity(ch) == "dense" else "adapt_plain"
        model = model_for(route)
        tin = system + _tokens(chapters_mod.render(ch.blocks)) + 200
        tout = int(ch.stats.prose_words * 1.4) + 60 * ch.stats.code_blocks + 80 * ch.stats.tables
        cost = usd(model, tin, tout)
        rows.append((f"chapter {ch.index}: {ch.title[:40]}", model, cost))
        total += cost
    lst = model_for("listing")
    cost = usd(lst, 2500, 200)
    rows.append(("listing", lst, cost))
    total += cost
    for name, model, cost in rows:
        print(f"  {name:<52} {model:<28} ${cost:.4f}")
    print(f"  {'estimated total (before thinking tokens, without caching)':<81} ${total:.4f}")


def _download_cover(image_url: str, work: Path, _log: Callable[[str], None] = print) -> Path | None:
    if not image_url.startswith("http"):
        return None
    try:
        ctype, content = get_public(image_url, accept="image/")
    except Exception as e:  # a missing cover never fails the article
        _log(f"no cover: {e}")
        return None
    ext = "png" if "png" in ctype else "jpg" if "jpeg" in ctype or "jpg" in ctype else None
    if not ext:
        return None
    path = work / f"cover.{ext}"
    path.write_bytes(content)
    return path
