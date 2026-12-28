"""`bookit-service`: run the API, the worker, or the database migrations."""

from __future__ import annotations

import argparse
import sys
from getpass import getpass
from importlib import resources


def migrate() -> None:
    from alembic import command
    from alembic.config import Config

    from .settings import get_settings

    cfg = Config()
    cfg.set_main_option("script_location", str(resources.files("bookit.service") / "migrations"))
    cfg.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
    command.upgrade(cfg, "head")


def set_password(username: str, create: bool) -> None:
    from fastapi import HTTPException

    from . import auth
    from .db import session

    with session() as db:
        user = auth.find_user(db, username)
        if user is None and not create:
            sys.exit(f"There is no account called {username!r}. Add --create to make it.")
        if sys.stdin.isatty():
            password = getpass("New password: ")
            if getpass("Again: ") != password:
                sys.exit("The two passwords differ. Nothing was changed.")
        else:
            password = sys.stdin.readline().rstrip("\r\n")
        try:
            if user is None:
                user = auth.create_user(db, username, password)
            else:
                auth.set_password(db, user, password)
        except HTTPException as e:
            sys.exit(e.detail)
        print(f"Password saved for {user.username}. Any browser signed in to this account has to sign in again.")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="bookit-service")
    sub = p.add_subparsers(dest="cmd", required=True)
    api = sub.add_parser("api", help="migrate the database, then serve the API and the PWA")
    api.add_argument("--host", default="0.0.0.0")
    api.add_argument("--port", type=int, default=8000)
    sub.add_parser("worker", help="run pipeline jobs from the queue")
    sub.add_parser("migrate", help="bring the database schema up to date")
    sub.add_parser("gen-key", help="print a new BOOKIT_SECRET_KEY")
    pw = sub.add_parser("set-password", help="set an account's password (asks for it, or reads one line from stdin)")
    pw.add_argument("username")
    pw.add_argument("--create", action="store_true", help="make the account if there is none")
    args = p.parse_args(argv)

    if args.cmd == "migrate":
        migrate()
    elif args.cmd == "api":
        import uvicorn

        migrate()
        uvicorn.run("bookit.service.api:app", host=args.host, port=args.port, proxy_headers=True,
                    forwarded_allow_ips="*")
    elif args.cmd == "set-password":
        set_password(args.username, args.create)
    elif args.cmd == "worker":
        from .worker import main as worker_main

        worker_main()
    elif args.cmd == "gen-key":
        from .crypto import generate_key

        print(generate_key())
