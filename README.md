# Bookit

Turn a web article into an audiobook: paste a link, get an `.m4a` with chapters,
rewritten for listening (tables spoken as comparisons, code described instead
of read out, images described) and read by a natural voice.

This is the first phase: a command-line pipeline to tune the rewrite and the
voice on real articles before building the service and the app. The full plan
is in the [architecture doc](https://claude.ai/artifact/CRrnfbrj3guS7Sbf8HWti5).

## Quick start

```sh
uv sync --extra local-tts            # Python 3.13; local-tts adds Kokoro on CPU
export ANTHROPIC_API_KEY=...         # or: ant auth login

uv run bookit https://example.com/some-article
```

The first run downloads the Kokoro model (about 350 MB) to `~/.cache/bookit/kokoro`.
Output lands in `work/<article>/`: the `.m4a`, `manifest.json` (metadata,
chapter offsets, models used, cost), `adapted/script.txt` (what was read
aloud) and `costs.json` (every model call with tokens and dollars).

Useful flags:

| Flag | What it does |
| --- | --- |
| `--estimate` | Fetch and split, print the expected AI cost per chapter, stop |
| `--offline` | No AI at all: read prose as is, announce code and tables. A baseline to compare against |
| `--max-chapters N` | Narrate only the first N chapters, for quick listening tests |
| `--redo STAGE` | Throw away one stage's saved output (and everything after it) and re-run, e.g. `--redo adapt` after changing a prompt |
| `--stop-after STAGE` | Stop early, e.g. `--stop-after adapt` to read the script before spending time on audio |
| `--voice af_heart` / `--speed 1.1` | Kokoro voice and speed |
| `--tts http --tts-url http://kokoro:8880` | Use a Kokoro-FastAPI server (or any OpenAI-compatible `/v1/audio/speech`) instead of local CPU |
| `--config my.toml` | Change which model does which job |

On a 4-core CPU, local Kokoro speaks about 4.5 times faster than real time.

## Pipeline

Each stage saves its output in the work directory and is skipped next time, so
a prompt change re-runs only what it affects.

1. **fetch**: plain HTTP. Refuses private and cluster addresses on every redirect hop.
2. **extract**: pages with `<article>` or `<main>` are walked directly; others go through trafilatura. Hidden tooltips, code line numbers and interactive controls are removed first.
3. **chapters**: split at the shallowest heading level used more than once; long runs without headings are cut into parts.
4. **triage** (Haiku 5.5): is it an article, which chapters to skip (quizzes, cheat sheets), which are dense.
5. **images** (Haiku 5.5 vision): one to three spoken sentences per informative image.
6. **adapt**: the listening rewrite, one call per chapter. Plain chapters go to Haiku 5.5, chapters with code or tables to Sonnet 5.5. A rewrite that comes back more than 15% shorter than the chapter's prose is retried on the next model up.
7. **listing** (Haiku 5.5): library blurb and tags.
8. **speech**: deterministic clean-up (URLs, abbreviations, symbols), then Kokoro, paragraph by paragraph with pauses.
9. **package**: ffmpeg joins everything into one AAC `.m4a` with chapter markers, loudness normalized, cover embedded.

Model routing, effort levels, prices and the per-article budget (default $1)
live in [`src/bookit/default_config.toml`](src/bookit/default_config.toml). A model
named `ollama/<name>` runs on a local Ollama server instead.

## Tests

```sh
uv run pytest
```
