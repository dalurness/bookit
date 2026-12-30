"""Sign-in with a username and password, and browser sessions.

Passwords are stored as scrypt hashes. A session lasts a year from the last
time the app was opened, in an HttpOnly cookie; only the SHA-256 hash of its
token is stored. An account made before passwords existed has none until its
owner sets one, from a browser still signed in or with
`bookit-service set-password`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
from datetime import timedelta
from functools import lru_cache

from fastapi import Cookie, Depends, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import AuthSession, LoginAttempt, User, get_db, now

COOKIE = "bookit_session"
SESSION_TTL = timedelta(days=365)
RENEW_AFTER = timedelta(days=1)  # don't write to the database on every visit

USERNAME_RE = re.compile(r"[a-z0-9._@+-]{3,64}")
PASSWORD_MIN, PASSWORD_MAX = 10, 200

# Wrong passwords allowed in ATTEMPT_WINDOW. The second is high because anyone
# can use it up for someone else's username; it only delays new sign-ins.
ATTEMPT_WINDOW = timedelta(minutes=15)
ATTEMPTS_PER_ADDRESS = 10
ATTEMPTS_PER_USERNAME = 50
SIGNUPS_PER_ADDRESS = 5  # also in ATTEMPT_WINDOW, taken usernames included
SIGNUP = "(sign-up)"  # in place of the username on those rows; not a valid one

# 32 MB of memory and about a quarter of a second for each hash.
SCRYPT = {"n": 2**15, "r": 8, "p": 3}
_hashing = threading.BoundedSemaphore(4)  # so a burst of sign-ins can't exhaust memory


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# --- passwords --------------------------------------------------------------


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _hashing:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, **SCRYPT)
    return "$".join(["scrypt", *(str(v) for v in SCRYPT.values()), *(base64.b64encode(b).decode() for b in (salt, digest))])


def _matches(password: str, stored: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, base64.b64decode(salt), int(n), int(r), int(p)), base64.b64decode(digest))


@lru_cache
def _nobodys_hash() -> str:
    return hash_password(secrets.token_urlsafe(16))


def normalize_username(username: str) -> str:
    return username.strip().lower()


def new_username(username: str) -> str:
    username = normalize_username(username)
    if not USERNAME_RE.fullmatch(username):
        raise HTTPException(422, "Usernames are 3 to 64 letters, digits or . _ - + @")
    return username


def check_new_password(password: str) -> None:
    if len(password) < PASSWORD_MIN:
        raise HTTPException(422, f"Use at least {PASSWORD_MIN} characters for the password.")
    if len(password) > PASSWORD_MAX:
        raise HTTPException(422, f"Use at most {PASSWORD_MAX} characters for the password.")


def verify_password(db: Session, user: User | None, username: str, password: str, address: str) -> bool:
    """Check a password, or refuse with 429 after too many wrong ones.

    The attempt is saved before the check, so many at once can't slip past the
    limit, and removed if the password is right. A username that doesn't exist
    takes as long as one that does.
    """
    attempt = LoginAttempt(username=username[:320], address=address[:64])
    db.add(attempt)
    db.execute(delete(LoginAttempt).where(LoginAttempt.created_at < now() - ATTEMPT_WINDOW))
    db.commit()
    recent = select(func.count()).select_from(LoginAttempt).where(LoginAttempt.created_at > now() - ATTEMPT_WINDOW)
    if (
        db.scalar(recent.where(LoginAttempt.address == attempt.address, LoginAttempt.username != SIGNUP)) > ATTEMPTS_PER_ADDRESS
        or db.scalar(recent.where(LoginAttempt.username == attempt.username)) > ATTEMPTS_PER_USERNAME
    ):
        db.delete(attempt)
        db.commit()
        raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
    stored = user.password_hash if user else None
    db.commit()  # don't hold a connection's transaction open while hashing
    ok = _matches(password[:PASSWORD_MAX + 1], stored or _nobodys_hash()) and stored is not None
    if ok:
        db.delete(attempt)
        db.commit()
    return ok


# --- accounts and sessions ----------------------------------------------------


def find_user(db: Session, username: str) -> User | None:
    return db.scalar(select(User).where(User.username == normalize_username(username)))


def sign_in(db: Session, username: str, password: str, address: str) -> str:
    """Returns a new session token."""
    username = normalize_username(username)
    user = find_user(db, username)
    if not verify_password(db, user, username, password, address):
        raise HTTPException(401, "Wrong username or password.")
    return start_session(db, user)


def sign_up(db: Session, username: str, password: str, address: str) -> str:
    """Create an account. Returns a session token for it."""
    new_username(username)
    check_new_password(password)
    db.execute(delete(LoginAttempt).where(LoginAttempt.created_at < now() - ATTEMPT_WINDOW))
    db.add(LoginAttempt(username=SIGNUP, address=address[:64]))
    db.commit()
    if db.scalar(select(func.count()).select_from(LoginAttempt).where(
        LoginAttempt.username == SIGNUP, LoginAttempt.address == address[:64])) > SIGNUPS_PER_ADDRESS:
        raise HTTPException(429, "Too many new accounts from here. Try again in 15 minutes.")
    return start_session(db, create_user(db, username, password))


def create_user(db: Session, username: str, password: str) -> User:
    username = new_username(username)
    check_new_password(password)
    user = User(username=username, password_hash=hash_password(password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "That username is taken.") from None
    return user


def set_password(db: Session, user: User, password: str, keep_session: str | None = None) -> None:
    """Change a password and sign out every other browser."""
    check_new_password(password)
    user.password_hash = hash_password(password)
    db.execute(delete(AuthSession).where(
        AuthSession.user_id == user.id, AuthSession.token_hash != (_hash(keep_session) if keep_session else "")))
    db.commit()


def start_session(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    db.execute(delete(AuthSession).where(AuthSession.expires_at < now()))
    db.add(AuthSession(token_hash=_hash(token), user_id=user.id, expires_at=now() + SESSION_TTL))
    db.commit()
    return token


def renew_session(db: Session, token: str) -> bool:
    """Give a session its full length again. False if it was renewed within the last day."""
    sess = db.get(AuthSession, _hash(token))
    if sess is None or sess.expires_at > now() + SESSION_TTL - RENEW_AFTER:
        return False
    sess.expires_at = now() + SESSION_TTL
    db.commit()
    return True


def end_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == _hash(token)))
        db.commit()


def current_user(
    bookit_session: str | None = Cookie(default=None),
    db: Session = Depends(get_db, scope="function"),  # the same one as the route's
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
