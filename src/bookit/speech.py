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


# Fixed pronunciations, applied to every chapter so a name always sounds the
# same. The rewrite keeps these names spelled as written and leaves saying
# them to this list.
PRONUNCIATIONS: dict[str, str] = {
    "kubectl": "kube control",
    "kubeadm": "kube admin",
    "etcd": "et see dee",
    "nginx": "engine x",
    "PostgreSQL": "postgres Q L",
}
_PRONOUNCE = re.compile(r"\b(" + "|".join(map(re.escape, PRONUNCIATIONS)) + r")\b", re.I)
_PRONOUNCED = {k.lower(): v for k, v in PRONUNCIATIONS.items()}


def _url_words(m: re.Match[str]) -> str:
    host = urlsplit(m.group(0)).hostname or "the web"
    return "a link to " + host.removeprefix("www.")


def normalize(text: str) -> str:
    text = _URL.sub(_url_words, text)
    text = _PRONOUNCE.sub(lambda m: _PRONOUNCED[m.group(1).lower()], text)
    for pattern, repl in _REPLACEMENTS:
        text = pattern.sub(repl, text)
    return text.strip()


_SECTION = re.compile(r"^\[\[section:\s*(.+?)\]\]$")


def segments(text: str) -> list[tuple[str, str]]:
    """Split narration into ("speak", text) and ("section", title) segments.

    Section markers are never spoken; they record where a sub-heading was so
    the player can jump there.
    """
    out: list[tuple[str, str]] = []
    for p in re.split(r"\n\s*\n", text):
        p = p.strip()
        if not p:
            continue
        m = _SECTION.match(p)
        if m:
            out.append(("section", m.group(1).strip()))
        else:
            out.append(("speak", normalize(p)))
    return out


def intro(title: str, author: str, site: str) -> str:
    parts = [title.rstrip(".") + "."]
    if author:
        parts.append(f"By {author}.")
    if site:
        parts.append(f"From {site}.")
    return " ".join(parts)
