"""Service settings, read from BOOKIT_* environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(f"BOOKIT_{name}", default)


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path  # work directories live here, and finished audio if there is no bucket
    s3_bucket: str  # an S3-compatible bucket for finished audio and covers; empty keeps them in data_dir
    s3_endpoint: str
    s3_region: str
    s3_access_key: str
    s3_secret_key: str
    public_url: str  # used to build sign-in links
    secret_key: str  # base64, 32 bytes; empty means read or create data_dir/secret.key
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    login_emails_per_hour: int  # across everyone
    dev_login_links: bool  # no SMTP: show the sign-in link in the page instead of mailing it
    cookie_secure: bool
    web_dir: Path | None  # built PWA to serve at /, if present
    tts_url: str
    voice: str
    speed: float
    config_path: Path | None  # model routing config; None uses the built-in one
    daily_limit: int  # articles one user can submit per day
    max_words: int  # longest article the service will narrate

    @property
    def work_root(self) -> Path:
        return self.data_dir / "articles"


@lru_cache
def get_settings() -> Settings:
    web = _env("WEB_DIR")
    cfg = _env("CONFIG")
    return Settings(
        database_url=_env("DATABASE_URL", "postgresql+psycopg://bookit:bookit@localhost:5432/bookit"),
        data_dir=Path(_env("DATA_DIR", "./data")),
        s3_bucket=_env("S3_BUCKET"),
        s3_endpoint=_env("S3_ENDPOINT"),
        s3_region=_env("S3_REGION", "garage"),
        s3_access_key=_env("S3_ACCESS_KEY"),
        s3_secret_key=_env("S3_SECRET_KEY"),
        public_url=_env("PUBLIC_URL", "http://localhost:8080").rstrip("/"),
        secret_key=_env("SECRET_KEY"),
        smtp_host=_env("SMTP_HOST"),
        smtp_port=int(_env("SMTP_PORT", "587")),
        smtp_user=_env("SMTP_USER"),
        smtp_password=_env("SMTP_PASSWORD"),
        smtp_from=_env("SMTP_FROM", "Bookit <bookit@localhost>"),
        login_emails_per_hour=int(_env("LOGIN_EMAILS_PER_HOUR", "30")),
        dev_login_links=_env("DEV_LOGIN_LINKS", "0") == "1",
        cookie_secure=_env("COOKIE_SECURE", "0") == "1",
        web_dir=Path(web) if web else None,
        tts_url=_env("TTS_URL", "http://localhost:8880"),
        voice=_env("VOICE", "af_heart"),
        speed=float(_env("SPEED", "1.0")),
        config_path=Path(cfg) if cfg else None,
        daily_limit=int(_env("DAILY_LIMIT", "20")),
        max_words=int(_env("MAX_WORDS", "30000")),
    )
