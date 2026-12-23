"""Bookit: turn a web article into an audiobook."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .pipeline import STAGES, NotAnArticle, Options, run
from .providers import DEFAULT_PROVIDER, PROVIDERS


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="bookit", description="Turn a web article into an audiobook (.m4a with chapters).")
    p.add_argument("source", help="article URL, or a saved HTML file")
    p.add_argument("--url", help="the article's URL, when SOURCE is a saved file")
    p.add_argument("--work", type=Path, default=Path("work"), help="where per-article work directories go (default: ./work)")
    p.add_argument("--offline", action="store_true", help="no AI: read prose as is and announce code and tables")
    p.add_argument("--provider", choices=list(PROVIDERS), default=DEFAULT_PROVIDER, help=f"which AI provider rewrites the article, using its API key from the environment (default: {DEFAULT_PROVIDER})")
    p.add_argument("--config", type=Path, help="model routing config (default: the built-in default_config.toml)")
    p.add_argument("--tts", choices=["local", "http"], default="local", help="local Kokoro on this machine, or an OpenAI-compatible speech server")
    p.add_argument("--tts-url", default="http://localhost:8880", help="speech server base URL for --tts http (Kokoro-FastAPI default)")
    p.add_argument("--voice", default="af_heart", help="Kokoro voice (default: af_heart)")
    p.add_argument("--speed", type=float, default=1.0, help="speaking speed (default: 1.0)")
    p.add_argument("--redo", choices=STAGES, help="discard this stage's saved output and every later stage's, then run")
    p.add_argument("--stop-after", choices=STAGES, help="stop once this stage is done")
    p.add_argument("--estimate", action="store_true", help="fetch and split, print the expected AI cost, and stop")
    p.add_argument("--max-chapters", type=int, help="narrate only the first N chapters (for quick tests)")
    args = p.parse_args(argv)

    needs_voice = not args.estimate and (
        not args.stop_after or STAGES.index(args.stop_after) >= STAGES.index("speech")
    )
    voice = None
    if needs_voice:
        if args.tts == "local":
            from .tts import LocalKokoro

            voice = LocalKokoro(args.voice, args.speed)
        else:
            from .tts import HttpSpeech

            voice = HttpSpeech(args.tts_url, args.voice, args.speed)

    try:
        run(
            Options(
                source=args.source,
                work_root=args.work,
                url=args.url,
                offline=args.offline,
                provider=args.provider,
                config_path=args.config,
                voice=voice,
                redo=args.redo,
                stop_after=args.stop_after,
                max_chapters=args.max_chapters,
                estimate=args.estimate,
            )
        )
    except NotAnArticle as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        sys.exit(130)
