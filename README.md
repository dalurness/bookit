# Bookit

Turn a web article into an audiobook: paste a link, get an `.m4a` with chapters,
rewritten for listening (tables spoken as comparisons, code described instead
of read out, images described) and read by a natural voice.

It comes in two shapes that share one pipeline: a command line for tuning
prompts and voices, and a web service with an installable app (sign in, add a
link, listen). The full plan is in the
[architecture doc](https://claude.ai/artifact/CRrnfbrj3guS7Sbf8HWti5).

## Run it locally (docker compose)

Needs Docker (Docker Desktop on Windows or macOS).

```sh
docker compose up --build
```

Then open <http://localhost:8080>:

1. Choose **Create an account** and pick a username and password.
2. Open **Settings** and paste an API key from Anthropic, OpenAI, Google Gemini,
   xAI (Grok) or OpenRouter. It is checked with that provider, then stored encrypted; only
   its last four characters are shown. Save several to choose per article.
3. **+ Add** a link and press *Check*. It shows how long the article is and what
   each of your AI providers would cost, before anything is spent. Tick *Quick
   test* to narrate only the first chapters while trying things out, or pick
   *Read as is, without AI* for a free run.
4. The article page shows each stage as it runs, what has been spent, and a
   *Stop* button. When it is done, press play.

The first start pulls the Kokoro voice image (a few GB) and can take a minute
before the voice answers; the worker waits for it. With an NVIDIA GPU the voice
is much faster:

```sh
docker compose -f compose.yaml -f compose.gpu.yaml up --build
```

RTX 50-series (Blackwell) cards need a voice image built for CUDA 12.8, which
`compose.blackwell.yaml` builds from Kokoro-FastAPI's source (slow the first
time):

```sh
docker compose -f compose.yaml -f compose.blackwell.yaml up --build
```

What runs: Postgres, the Kokoro-FastAPI voice server, the API (which also
serves the app) and one worker. Audio, work files and the encryption key live
in the `data` volume; `docker compose down -v` wipes everything.

The app listens on this machine only (127.0.0.1:8080), without HTTPS, and anyone
who can reach the port can create an account. To use it from a phone on a network
you trust, open the port with `BOOKIT_PORT=8080 docker compose up`. Installing it
as an app needs HTTPS, which comes with the cluster deploy.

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
| `--estimate` | Fetch and split, print the expected AI cost per chapter and the audio length, stop |
| `--offline` | No AI at all: read prose as is, announce code and tables. A baseline to compare against |
| `--max-chapters N` | Narrate only the first N chapters, for quick listening tests |
| `--redo STAGE` | Throw away one stage's saved output (and everything after it) and re-run, e.g. `--redo adapt` after changing a prompt |
| `--stop-after STAGE` | Stop early, e.g. `--stop-after adapt` to read the script before spending time on audio |
| `--provider openai` | Which AI provider rewrites the article: `anthropic` (default), `openai`, `google`, `xai` or `openrouter` |
| `--voice af_heart` / `--speed 1.1` | Kokoro voice and speed |
| `--tts http --tts-url http://kokoro:8880` | Use a Kokoro-FastAPI server (or any OpenAI-compatible `/v1/audio/speech`) instead of local CPU |
| `--config my.toml` | Change which model does which job |

On a 4-core CPU, local Kokoro speaks about 4.5 times faster than real time.

## Pipeline

Each stage saves its output in the work directory and is skipped next time, so
a prompt change re-runs only what it affects.

1. **fetch**: plain HTTP. Refuses private and cluster addresses on every redirect hop.
2. **extract**: pages with `<article>` or `<main>` are walked directly; others go through trafilatura. Hidden tooltips and code line numbers are removed first. Interactive widgets (demos, simulators, step-throughs) are marked, so the rewrite turns them into a spoken walkthrough instead of reading their buttons and labels.
3. **chapters**: split at the shallowest heading level used more than once; long runs without headings are cut into parts.
4. **triage** (light model): is it an article, which chapters to skip (quizzes, cheat sheets), which are dense.
5. **images** (light model): one to three spoken sentences per informative image.
6. **adapt**: the listening rewrite, one call per chapter. Plain chapters go to the light model, chapters with code or tables to the strong one. A rewrite that comes back more than 15% shorter than the chapter's prose is retried on the strong model.
7. **listing** (light model): library blurb and tags.
8. **speech**: deterministic clean-up (URLs, abbreviations, symbols, and a fixed pronunciation list in `speech.py` so names like kubectl always sound the same), then Kokoro, paragraph by paragraph with pauses.
9. **package**: ffmpeg joins everything into one AAC `.m4a` with chapter markers, loudness normalized, cover embedded.

Each AI provider has a light and a strong model:

| Provider | Light | Strong | Key for the command line |
| --- | --- | --- | --- |
| Anthropic (default) | `claude-haiku-5-5` | `claude-sonnet-5-5` | `ANTHROPIC_API_KEY` |
| OpenAI | `gpt-6-luna` | `gpt-6.1-terra` | `OPENAI_API_KEY` |
| Google Gemini | `gemini-3.5-flash-lite` | `gemini-helium` | `GEMINI_API_KEY` |
| xAI Grok | `grok-4.3` | `grok-4.7` | `XAI_API_KEY` |
| OpenRouter | `anthropic/claude-haiku-5.5` | `anthropic/claude-sonnet-5.5` | `OPENROUTER_API_KEY` |

OpenRouter can run models from any maker: change its two lines in the config.
Adding a provider means one adapter in [`providers.py`](src/bookit/providers.py)
and its models and prices in the config.

These models, effort levels, prices and the per-article budget (default $1)
live in [`src/bookit/default_config.toml`](src/bookit/default_config.toml). A model
named `ollama/<name>` runs on a local Ollama server instead.

## The web service

`src/bookit/service/` holds the service; `web/` holds the app (React, Vite,
TanStack Query, Tailwind, vite-plugin-pwa). One image runs both halves:
`bookit-service api` and `bookit-service worker`.

- **Accounts**: username and password. The library is visible to signed-in
  users only. The sign-in page offers new accounts only with
  `BOOKIT_ALLOW_SIGNUP=1` (compose sets it). Without it, add one with
  `bookit-service set-password <username> --create`; the same command without
  `--create` resets a forgotten password, since there is no email to do it by.
  Passwords are stored as scrypt hashes, and wrong ones are limited per address
  and per username, as are new accounts per address. A browser stays signed in for a year from the last time the
  app was opened, by an HttpOnly cookie; only a hash of its token is stored.
  Changing a password signs out every other browser.
- **Per-user API keys**: each user saves their own key for one or more AI
  providers in Settings. Keys are encrypted with AES-256-GCM, bound to the
  user's id and the provider, under a server key from
  `BOOKIT_SECRET_KEY` (or a generated `secret.key` in the data directory). The
  worker decrypts one only for the length of that user's job. An article
  submitted without AI needs no key.
- **Work queue**: the `jobs` table. Workers claim jobs with
  `SELECT … FOR UPDATE SKIP LOCKED`, keep a heartbeat, and requeue jobs whose
  worker died. Each article has its own work directory, so a retry resumes at
  the first unfinished stage instead of paying for earlier ones again.
- **Estimates**: a scan fetches and splits the page without AI. The cost comes
  from token counts measured on real runs ([`estimate.py`](src/bookit/estimate.py)),
  then is corrected per provider by the median of how its last 20 finished jobs
  compared with their estimates.
- **Stopping and continuing**: every chapter is saved as it is rewritten. A run
  can be stopped by whoever started it, and stops by itself at the spending
  limit they set. It finishes the call it is on, so it can end slightly over.
  Anyone can then continue an unfinished article from Discover, on their own key.
- **Versions**: finished audiobooks are shared by everyone, and a page can have
  several versions, each its own `articles` row with the same `url`. They are
  told apart by the models that made them, the date, and whether the article's
  text differs, with credit to everyone who paid for chapters. Lists show one
  version per page: the one you have listened to, else the newest. People appear
  under the name they set in Settings, never their username.
- **Quick tests** (only the first chapters) are private to whoever ran them and
  never count as versions of the full article.
- **Library and history**: each user's library holds what they added, saved or
  listened to for 30 seconds. Removing an article from it keeps the listening
  history, place and read mark. An article can't be deleted while it is in
  someone else's library, or when someone else paid for part of it.
- **Listening queue**: each user's own list of what to play next, kept on the
  server. When one article ends, the next that has audio starts by itself. An
  article leaves the queue when it is finished or marked read; one started from
  the queue moves to its top, and one skipped goes to its end. Articles can be
  queued while they are still being made. Without a connection the last known
  queue is shown, and only downloads in it play.
- **Discovery**: the Discover page shows the most listened-to and the most
  recently added articles. Popularity is the number of different people who
  listened for at least 30 seconds. Search covers titles, topics, authors,
  sites, blurbs and chapter names.
- **Deploying**: every push to `main` builds `ghcr.io/dalurness/bookit:sha-<commit>`.
  The homelab runs the tag written in `apps/bookit/app.yaml` of
  dalurness/homelab. A worker told to exit puts its job back in the queue, and
  the next one carries on from the last finished chapter.
- **Files**: with `BOOKIT_S3_BUCKET` set (plus `_ENDPOINT`, `_REGION`,
  `_ACCESS_KEY` and `_SECRET_KEY`), every file lives in that S3-compatible
  bucket: finished audio, covers, unfinished work and scans. Workers save each
  chapter there as it is done, so another one can carry on anywhere, and the
  data directory is only scratch space (set `BOOKIT_SECRET_KEY` too, or the
  generated key is lost with it). Without a bucket everything stays in the data
  directory, which the API and workers must share. Either way the API serves
  the files itself, to signed-in users only.
- **Limits**: `BOOKIT_DAILY_LIMIT` articles per user per day (20) and
  `BOOKIT_MAX_WORDS` words per article (30,000), on top of the
  spending limit of each run (the model config's budget when none is given).
- **Player**: one `.m4a` per article served with Range requests, chapters and
  sub-headings as jump points, 15/30 second skips, speed, sleep timer,
  lock-screen controls (Media Session), and listening position synced to the
  server.
- **Picking up again**: the app opens with what was played last in the player bar,
  paused at its place, including when that was on another device.
- **Offline**: audiobooks can be downloaded to the device (Cache storage) and
  played without a connection; the place reached is synced later. The Downloads
  page shows sizes and the browser's own estimate of the space allowed.
  Browsers only allow this, and installing the app, over HTTPS or on localhost.
- **While listening**: what is playing is also saved to the device in the
  background after 10 seconds, so a poor connection doesn't interrupt it. These
  copies are deleted a day after they were last played.

Settings are `BOOKIT_*` environment variables; see
[`settings.py`](src/bookit/service/settings.py). The ones that matter outside
compose: `BOOKIT_DATABASE_URL`, `BOOKIT_SECRET_KEY` (make one with
`bookit-service gen-key`), `BOOKIT_COOKIE_SECURE=1` behind HTTPS, and `BOOKIT_TTS_URL` (or `local` to run
Kokoro inside the worker, with the `local-tts` extra).

### Developing without Docker

```sh
uv sync --all-extras
export BOOKIT_DATABASE_URL=postgresql+psycopg://bookit:bookit@localhost:5432/bookit
export BOOKIT_ALLOW_SIGNUP=1 BOOKIT_TTS_URL=local
uv run bookit-service api        # migrates, then serves on :8000
uv run bookit-service worker
cd web && npm install && npm run dev   # http://localhost:5173, proxies /api to :8000
```

## Tests

```sh
uv run pytest
```

The service tests need an empty Postgres database they may wipe:
`BOOKIT_TEST_DATABASE_URL=postgresql+psycopg://bookit:bookit@localhost:5432/bookit_test uv run pytest`.
With `BOOKIT_TEST_S3_ENDPOINT`, `_BUCKET`, `_ACCESS_KEY` and `_SECRET_KEY` set
as well, they keep every file in that bucket instead of on disk. Run them both ways.

## License

[MIT](LICENSE).
