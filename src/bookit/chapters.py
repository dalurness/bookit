"""Stage 3: split the article into chapters and render blocks as text.

Deterministic, no AI. Chapters start at the article's top heading level; a
chapter with no headings that runs long is cut into parts at paragraph breaks.
"""

from __future__ import annotations

import re

from .models import Block, Chapter, ChapterStats

MAX_CHAPTER_WORDS = 2500
TARGET_PART_WORDS = 1500

_DECORATIVE = re.compile(r"(logo|avatar|icon|sprite|pixel|badge|spacer|tracking|gravatar|emoji)", re.I)


def _words(text: str) -> int:
    return len(text.split())


def block_words(block: Block, include_code: bool = True) -> int:
    if block.kind == "code":
        return _words(block.text) if include_code else 0
    if block.kind == "interactive":
        # Widget labels become a walkthrough, not narration to keep word for word.
        return sum(_words(i) for i in block.items) if include_code else 0
    if block.kind == "list":
        return sum(_words(i) for i in block.items)
    if block.kind == "table":
        return sum(_words(c) for row in block.rows for c in row)
    if block.kind == "image":
        return _words(block.alt or "") + _words(block.caption or "")
    return _words(block.text)


def is_decorative(block: Block) -> bool:
    """Images that carry no information: logos, avatars, tracking pixels."""
    return block.kind == "image" and bool(_DECORATIVE.search(block.src or ""))


def _stats(blocks: list[Block]) -> ChapterStats:
    return ChapterStats(
        words=sum(block_words(b) for b in blocks),
        prose_words=sum(block_words(b, include_code=False) for b in blocks),
        code_blocks=sum(b.kind == "code" for b in blocks),
        tables=sum(b.kind == "table" for b in blocks),
        images=sum(b.kind == "image" for b in blocks),
        interactive=sum(b.kind == "interactive" for b in blocks),
    )


def _split_long(title: str, blocks: list[Block]) -> list[tuple[str, list[Block]]]:
    if sum(block_words(b) for b in blocks) <= MAX_CHAPTER_WORDS:
        return [(title, blocks)]
    parts: list[list[Block]] = [[]]
    count = 0
    for b in blocks:
        if count >= TARGET_PART_WORDS and b.kind in ("paragraph", "heading"):
            parts.append([])
            count = 0
        parts[-1].append(b)
        count += block_words(b)
    if len(parts) == 1:
        return [(title, blocks)]
    return [(f"{title}, part {i + 1}", p) for i, p in enumerate(parts)]


def split(blocks: list[Block], title: str) -> list[Chapter]:
    blocks = [b for b in blocks if not is_decorative(b)]
    # Chapters start at the shallowest heading level used more than once; a
    # lone H1 is the article's title, not a chapter break.
    levels = [b.level for b in blocks if b.kind == "heading" and b.level]
    repeated = [lv for lv in set(levels) if levels.count(lv) > 1]
    top = min(repeated) if repeated else (min(levels) if levels else None)

    groups: list[tuple[str, list[Block]]] = []
    current_title = "Introduction"
    current: list[Block] = []
    for b in blocks:
        if b.kind == "heading" and b.level == top:
            if current:
                groups.append((current_title, current))
            current_title, current = b.text, []
        else:
            current.append(b)
    if current:
        groups.append((current_title, current))
    if not groups:
        raise ValueError("the article has no content blocks")
    if len(groups) == 1 and groups[0][0] == "Introduction":
        groups = [(title or "Article", groups[0][1])]

    chapters: list[Chapter] = []
    for group_title, group_blocks in groups:
        for part_title, part_blocks in _split_long(group_title, group_blocks):
            chapters.append(
                Chapter(index=len(chapters), title=part_title, blocks=part_blocks, stats=_stats(part_blocks))
            )
    return chapters


def heuristic_complexity(ch: Chapter) -> str:
    """Dense chapters (code, tables, interactive demos, many images) go to the stronger model."""
    s = ch.stats
    return "dense" if s.code_blocks or s.tables or s.interactive or s.images >= 2 else "plain"


def render(blocks: list[Block], image_descriptions: dict[str, str] | None = None) -> str:
    """Render blocks as light Markdown for the model to read."""
    image_descriptions = image_descriptions or {}
    out: list[str] = []
    for b in blocks:
        match b.kind:
            case "heading":
                out.append(f"{'#' * (b.level or 3)} {b.text}")
            case "paragraph":
                out.append(b.text)
            case "quote":
                out.append(f"> {b.text}")
            case "list":
                out.append("\n".join(f"- {i}" for i in b.items))
            case "code":
                out.append(f"```{b.language or ''}\n{b.text}\n```")
            case "table":
                rows = b.rows
                lines = ["| " + " | ".join(r) + " |" for r in rows]
                if len(lines) > 1:
                    lines.insert(1, "| " + " | ".join("---" for _ in rows[0]) + " |")
                out.append("\n".join(lines))
            case "image":
                parts = [f"alt: {b.alt}" if b.alt else "", f"caption: {b.caption}" if b.caption else ""]
                desc = image_descriptions.get(b.src or "")
                if desc:
                    parts.append(f"description: {desc}")
                out.append("[IMAGE " + "; ".join(p for p in parts if p) + "]")
            case "interactive":
                head = "[INTERACTIVE DEMO"
                if b.steps:
                    head += f": a step-through; the page text holds only step {b.step} of {b.steps}"
                body = "\n".join(f"- {i}" for i in b.items)
                out.append(f"{head}]\n{body}\n[END INTERACTIVE DEMO]")
    return "\n\n".join(out)
