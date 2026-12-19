"""Stage 11: join chapter audio into one .m4a with chapter markers.

One file per article, not one per chapter: iOS home-screen apps can stall in
the background when switching tracks. Chapters live as MP4 chapter markers and
as offsets in manifest.json for the player.
"""

from __future__ import annotations

import subprocess
from pathlib import Path


def _escape(value: str) -> str:
    for ch in ("\\", "=", ";", "#", "\n"):
        value = value.replace(ch, "\\" + ch)
    return value


def build_m4a(
    wavs: list[Path],
    chapters: list[tuple[str, float, float]],
    out: Path,
    tags: dict[str, str],
    cover: Path | None = None,
    bitrate: str = "64k",
) -> None:
    """chapters: (title, start_seconds, end_seconds) in the order of wavs."""
    work = out.parent
    concat = work / "concat.txt"
    concat.write_text("".join(f"file '{w.resolve()}'\n" for w in wavs))
    meta = work / "chapters.ffmeta"
    lines = [";FFMETADATA1"] + [f"{k}={_escape(v)}" for k, v in tags.items() if v]
    for title, start, end in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}", f"END={int(end * 1000)}", f"title={_escape(title)}"]
    meta.write_text("\n".join(lines) + "\n")

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", str(concat), "-i", str(meta)]
    if cover:
        cmd += ["-i", str(cover)]
    cmd += ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
    if cover:
        cmd += ["-map", "2:v", "-c:v", "copy", "-disposition:v", "attached_pic"]
    cmd += ["-af", "loudnorm=I=-18:TP=-1.5:LRA=11", "-ar", "24000", "-ac", "1",
            "-c:a", "aac", "-b:a", bitrate, "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
