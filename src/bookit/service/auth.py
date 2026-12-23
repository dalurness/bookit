"""Sign-in by email link, and browser sessions.

Anyone can sign up: asking for a link with a new address creates the account
when the link is used. Links last 15 minutes and work once. Sessions last 60
days in an HttpOnly cookie. Only SHA-256 hashes of tokens are stored.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import smtplib
from datetime import timedelta
from email.message import EmailMessage

from fastapi import Cookie, Depends, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .db import AuthSession, LoginToken, User, get_db, now
from .settings import get_settings

log = logging.getLogger("bookit.auth")

COOKIE = "bookit_session"
LINK_TTL = timedelta(minutes=15)
SESSION_TTL = timedelta(days=60)
LINKS_PER_EMAIL = 3  # in LINK_TTL
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 320 or not EMAIL_RE.match(email):
        raise HTTPException(422, "That doesn't look like an email address.")
    return email


def _limit_links(db: Session, email: str) -> None:
    """Asking for a link needs no account, so keep it from being used to flood an inbox or run up the mail bill."""
    recent = select(func.count()).select_from(LoginToken)
    if db.scalar(recent.where(LoginToken.email == email, LoginToken.created_at > now() - LINK_TTL)) >= LINKS_PER_EMAIL:
        raise HTTPException(429, "We've already sent you a few links. Check your email, or try again in 15 minutes.")
    if db.scalar(recent.where(LoginToken.created_at > now() - timedelta(hours=1))) >= get_settings().login_emails_per_hour:
        log.error("sign-in email limit reached; not sending more this hour")
        raise HTTPException(429, "Too many people are signing in right now. Try again later.")


def create_login_link(db: Session, email: str) -> str:
    _limit_links(db, email)
    token = secrets.token_urlsafe(32)
    db.add(LoginToken(token_hash=_hash(token), email=email, expires_at=now() + LINK_TTL))
    db.execute(delete(LoginToken).where(LoginToken.expires_at < now() - timedelta(days=1)))
    db.commit()
    return f"{get_settings().public_url}/api/auth/verify?token={token}"


def send_login_link(email: str, link: str) -> bool:
    """Mail the link. Returns False when no SMTP server is configured."""
    s = get_settings()
    if not s.smtp_host:
        log.warning("no SMTP configured; sign-in link for %s: %s", email, link)
        return False
    msg = EmailMessage()
    msg["Subject"] = "Your Bookit sign-in link"
    msg["From"] = s.smtp_from
    msg["To"] = email
    msg.set_content(f"Open this link to sign in to Bookit. It works once, for 15 minutes.\n\n{link}\n\n"
                    "If you didn't ask for it, ignore this email.")
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
        smtp.starttls()
        if s.smtp_user:
            smtp.login(s.smtp_user, s.smtp_password)
        smtp.send_message(msg)
    return True


def redeem_login_token(db: Session, token: str) -> str | None:
    """Use a sign-in link. Returns a new session token, or None if the link is bad."""
    row = db.get(LoginToken, _hash(token), with_for_update=True)
    if row is None or row.used_at is not None or row.expires_at < now():
        return None
    row.used_at = now()
    user = db.scalar(select(User).where(User.email == row.email))
    if user is None:
        user = User(email=row.email)
        db.add(user)
        db.flush()
    session_token = secrets.token_urlsafe(32)
    db.add(AuthSession(token_hash=_hash(session_token), user_id=user.id, expires_at=now() + SESSION_TTL))
    db.commit()
    return session_token


def end_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == _hash(token)))
        db.commit()


def current_user(
    bookit_session: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> User:
    """FastAPI dependency: the signed-in user, or 401. Everything but sign-in needs it."""
    if not bookit_session:
        raise HTTPException(401, "Sign in first.")
    sess = db.get(AuthSession, _hash(bookit_session))
    if sess is None or sess.expires_at < now():
        raise HTTPException(401, "Your session has ended. Sign in again.")
    user = db.get(User, sess.user_id)
    if user is None:
        raise HTTPException(401, "Sign in first.")
    return user
