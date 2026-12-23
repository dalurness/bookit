"""Data shapes shared by the pipeline stages.

Every stage reads and writes these as JSON in the article's work directory, so a
stage can be re-run on its own without repeating the ones before it.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

BlockKind = Literal["heading", "paragraph", "list", "quote", "table", "code", "image", "interactive"]


class Block(BaseModel):
    kind: BlockKind
    text: str = ""
    level: int | None = None  # heading level, 1-6
    items: list[str] = Field(default_factory=list)  # list items
    rows: list[list[str]] = Field(default_factory=list)  # table rows, first may be a header
    language: str | None = None  # code language when known
    src: str | None = None  # image URL
    alt: str | None = None
    caption: str | None = None
    # interactive: labels and text of a widget, one per item; step/steps when
    # it is a step-through demo whose page HTML holds only the current step.
    step: int | None = None
    steps: int | None = None


class Metadata(BaseModel):
    url: str
    title: str = ""
    author: str = ""
    date: str = ""
    site_name: str = ""
    description: str = ""
    image: str = ""  # lead image, used for the cover


class Extracted(BaseModel):
    metadata: Metadata
    blocks: list[Block]


class ChapterStats(BaseModel):
    words: int
    prose_words: int  # words outside code blocks: what narration should keep
    code_blocks: int
    tables: int
    images: int
    interactive: int = 0  # widgets the listener cannot use


class Chapter(BaseModel):
    index: int
    title: str
    blocks: list[Block]
    stats: ChapterStats


class ChapterPlan(BaseModel):
    index: int
    action: Literal["narrate", "skip"]
    complexity: Literal["plain", "dense"]
    reason: str = ""


class Triage(BaseModel):
    is_article: bool
    language: str
    chapters: list[ChapterPlan]
    notes: str = ""


class ListingInfo(BaseModel):
    blurb: str
    tags: list[str]


class AdaptedChapter(BaseModel):
    index: int
    title: str
    text: str
    model: str
    source_prose_words: int
    words: int
    by: str = ""  # the run that wrote it (see pipeline.Options.run_id)
