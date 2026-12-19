"""Stage 9: prepare narration text for the voice engine.

Deterministic clean-up of things TTS engines read badly. The rewrite already
handles most of this; these rules catch what slips through, and do all of the
work in offline mode.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_URL = re.compile(r"https?://[^\s)\]>]*[^\s)\]>.,;:!?'\"]")
_REPLACEMENTS = [
    (re.compile(r"\be\.g\.,?", re.I), "for example,"),
    (re.compile(r"\bi\.e\.,?", re.I), "that is,"),
    (re.compile(r"\betc\."), "and so on."),
    (re.compile(r"\bvs\.?(?=\s)"), "versus"),
    (re.compile(r"\s*->\s*"), " to "),
    (re.compile(r"\s*=>\s*"), " to "),
    (re.compile(r"\s+&\s+"), " and "),
    (re.compile(r"~(?=\d)"), "about "),
    (re.compile(r"\u2026"), "..."),
    (re.compile(r"[*_#`|]"), " "),
    (re.compile(r"[ \t]{2,}"), " "),
]


def _url_words(m: re.Match[str]) -> str:
    host = urlsplit(m.group(0)).hostname or "the web"
    return "a link to " + host.removeprefix("www.")


def normalize(text: str) -> str:
    text = _URL.sub(_url_words, text)
    for pattern, repl in _REPLACEMENTS:
        text = pattern.sub(repl, text)
    return text.strip()


def paragraphs(text: str) -> list[str]:
    return [normalize(p) for p in re.split(r"\n\s*\n", text) if p.strip()]


def intro(title: str, author: str, site: str) -> str:
    parts = [title.rstrip(".") + "."]
    if author:
        parts.append(f"By {author}.")
    if site:
        parts.append(f"From {site}.")
    return " ".join(parts)


def chapter_announcement(number: int, title: str) -> str:
    return f"Chapter {number}. {title.rstrip('.')}."
