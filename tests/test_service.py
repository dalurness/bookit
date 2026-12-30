"""Service tests: sign-in, encrypted per-user keys, the queue and the worker.

They need a Postgres server. Point BOOKIT_TEST_DATABASE_URL at an empty
database the tests may wipe, for example
postgresql+psycopg://bookit:bookit@localhost:5432/bookit_test
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import numpy as np
import pytest

DB_URL = os.environ.get("BOOKIT_TEST_DATABASE_URL")
# With these set, every service test keeps its files in that bucket instead of on disk.
S3 = {k: v for k in ("ENDPOINT", "BUCKET", "ACCESS_KEY", "SECRET_KEY") if (v := os.environ.get(f"BOOKIT_TEST_S3_{k}"))}
pytestmark = pytest.mark.skipif(not DB_URL, reason="set BOOKIT_TEST_DATABASE_URL to run the service tests")

FIXTURE = (Path(__file__).parent / "fixtures" / "sample.html").read_text()
ARTICLE_URL = "https://example.com/pods"


@pytest.fixture(scope="session")
def service(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    os.environ.update({
        "BOOKIT_DATABASE_URL": DB_URL,
        "BOOKIT_DATA_DIR": str(data),
        "BOOKIT_ALLOW_SIGNUP": "1",
        **{f"BOOKIT_S3_{k}": v for k, v in S3.items()},
    })
    from bookit.service import crypto, db, settings
    from bookit.service.cli import migrate

    settings.get_settings.cache_clear()
    crypto._server_key.cache_clear()
    db.engine.cache_clear()
    db._sessionmaker.cache_clear()
    with db.engine().begin() as conn:
        conn.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    migrate()
    return data


@pytest.fixture
def clean(service, monkeypatch):
    from bookit import pipeline
    from bookit.service import auth, db

    def no_network(url, accept):
        raise RuntimeError("no network in tests")

    monkeypatch.setattr(pipeline, "get_public", no_network)  # the cover image
    monkeypatch.setattr(auth, "SIGNUPS_PER_ADDRESS", 100)

    with db.engine().begin() as conn:
        conn.exec_driver_sql("TRUNCATE users, provider_keys, login_attempts, sessions, articles, jobs, listening_progress CASCADE")
    yield service
    if S3:  # nothing may depend on this machine's disk
        left = [p for d in ("articles", "scans") for p in (service / d).rglob("*") if p.is_file()]
        assert left == []


PASSWORD = "correct horse battery"


def browser():
    from fastapi.testclient import TestClient

    from bookit.service.api import app

    return TestClient(app)


def log_in(client, username: str, password: str = PASSWORD) -> int:
    return client.post("/api/auth/login", json={"username": username, "password": password}).status_code


def sign_in(username: str):
    client = browser()
    r = client.post("/api/auth/signup", json={"username": username, "password": PASSWORD})
    if r.status_code == 409:
        assert log_in(client, username) == 204
    else:
        assert r.status_code == 204
    return client


class SineVoice:
    def speak(self, text: str) -> np.ndarray:
        n = int(24000 * min(1.0, 0.02 * len(text.split())))
        return (0.1 * np.sin(np.arange(n) * 2 * np.pi * 220 / 24000)).astype(np.float32)


def test_key_encryption_is_bound_to_the_user(service):
    from cryptography.exceptions import InvalidTag

    from bookit.service import crypto

    blob = crypto.encrypt("sk-ant-secret-1234", "user-a", "anthropic")
    assert b"sk-ant" not in blob
    assert crypto.decrypt(blob, "user-a", "anthropic") == "sk-ant-secret-1234"
    with pytest.raises(InvalidTag):
        crypto.decrypt(blob, "user-b", "anthropic")
    with pytest.raises(InvalidTag):
        crypto.decrypt(blob, "user-a", "openai")
    assert (service / "secret.key").exists()


def test_everything_needs_sign_in(clean):
    from fastapi.testclient import TestClient

    from bookit.service.api import app

    client = TestClient(app)
    for path in ("/api/me", "/api/articles", "/api/queue"):
        assert client.get(path).status_code == 401


def test_sign_up_then_sign_in(clean):
    from bookit.service import db

    client = sign_in(" Dallin@Example.com ")
    me = client.get("/api/me").json()
    assert (me["username"], me["has_password"]) == ("dallin@example.com", True)
    assert "httponly" in browser().post("/api/auth/login", json={"username": "DALLIN@example.com", "password": PASSWORD}).headers["set-cookie"].lower()
    client.post("/api/auth/logout")
    assert client.get("/api/me").status_code == 401

    wrong = [browser().post("/api/auth/login", json={"username": u, "password": "not the password"}) for u in ("dallin@example.com", "nobody")]
    assert [r.status_code for r in wrong] == [401, 401]
    assert wrong[0].json() == wrong[1].json()  # doesn't tell which usernames exist
    with db.session() as s:
        assert PASSWORD not in s.query(db.User).one().password_hash

    again = browser().post("/api/auth/signup", json={"username": "dallin@example.com", "password": "another password"})
    assert again.status_code == 409
    for username, password in (("ab", PASSWORD), ("has space", PASSWORD), ("fine", "short")):
        assert browser().post("/api/auth/signup", json={"username": username, "password": password}).status_code == 422


def test_sign_up_can_be_closed(clean, monkeypatch):
    import dataclasses

    from bookit.service import api

    closed = dataclasses.replace(api.get_settings(), allow_signup=False)
    monkeypatch.setattr(api, "get_settings", lambda: closed)
    client = browser()
    assert client.get("/api/auth/options").json() == {"signup": False}
    assert client.post("/api/auth/signup", json={"username": "someone", "password": PASSWORD}).status_code == 403


def test_new_accounts_are_limited(clean, monkeypatch):
    from bookit.service import auth

    monkeypatch.setattr(auth, "SIGNUPS_PER_ADDRESS", 2)
    make = lambda name: browser().post("/api/auth/signup", json={"username": name, "password": PASSWORD}).status_code
    assert [make(n) for n in ("one", "two", "three")] == [204, 204, 429]
    assert log_in(browser(), "one") == 204


def test_an_account_from_before_passwords(clean):
    """It can't be signed in to, or claimed, until a browser still signed in sets a password."""
    from bookit.service import auth, db

    with db.session() as s:
        user = db.User(username="old@example.com")
        s.add(user)
        s.commit()
        token, other = auth.start_session(s, user), auth.start_session(s, user)
    assert log_in(browser(), "old@example.com", "") == 401
    assert browser().post("/api/auth/signup", json={"username": "old@example.com", "password": PASSWORD}).status_code == 409
    assert browser().put("/api/me/password", json={"new": PASSWORD}).status_code == 401

    client, elsewhere = browser(), browser()
    client.cookies.set("bookit_session", token)
    elsewhere.cookies.set("bookit_session", other)
    assert client.get("/api/me").json()["has_password"] is False
    assert client.put("/api/me/password", json={"new": "short"}).status_code == 422
    assert client.put("/api/me/password", json={"new": PASSWORD}).status_code == 204
    assert client.get("/api/me").json()["has_password"] is True
    assert elsewhere.get("/api/me").status_code == 401  # signed out
    assert log_in(browser(), "old@example.com") == 204

    assert client.put("/api/me/password", json={"new": "a new password"}).status_code == 403
    assert client.put("/api/me/password", json={"current": PASSWORD, "new": "a new password"}).status_code == 204
    assert log_in(browser(), "old@example.com") == 401


def test_wrong_passwords_are_limited(clean, monkeypatch):
    from fastapi.testclient import TestClient

    from bookit.service import auth
    from bookit.service.api import app

    sign_in("reader")
    assert [log_in(browser(), "reader", "wrong") for _ in range(11)] == [401] * 10 + [429]
    assert log_in(browser(), "reader") == 429
    elsewhere = lambda n: TestClient(app, client=(f"192.0.2.{n}", 1))
    assert log_in(elsewhere(1), "reader") == 204

    monkeypatch.setattr(auth, "ATTEMPTS_PER_USERNAME", 12)
    assert [log_in(elsewhere(n), "reader", "wrong") for n in range(2, 5)] == [401, 401, 429]


def test_sessions_last_a_year_and_renew(clean):
    from datetime import timedelta

    from bookit.service import db

    client = sign_in("reader")
    assert "set-cookie" not in client.get("/api/me").headers  # just started
    with db.session() as s:
        s.query(db.AuthSession).one().expires_at = db.now() + timedelta(days=30)
        s.commit()
    assert "Max-Age=31536000" in client.get("/api/me").headers["set-cookie"]
    with db.session() as s:
        row = s.query(db.AuthSession).one()
        assert row.expires_at > db.now() + timedelta(days=364)
        row.expires_at = db.now() - timedelta(seconds=1)
        s.commit()
    assert client.get("/api/me").status_code == 401


def test_set_password_command(clean, monkeypatch):
    import io

    from bookit.service.cli import main

    def run(*args, password=PASSWORD):
        monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))
        main(["set-password", *args])

    with pytest.raises(SystemExit, match="no account"):
        run("reader")
    with pytest.raises(SystemExit, match="at least 10"):
        run("reader", "--create", password="short")
    run("reader", "--create")
    client = browser()
    assert log_in(client, "Reader") == 204
    run("reader", password="a new password")
    assert client.get("/api/me").status_code == 401
    assert log_in(browser(), "reader", "a new password") == 204


def accept_all_keys(monkeypatch):
    from bookit.service import api

    monkeypatch.setattr(api, "check_key", lambda provider, key: (True, None))


def key_for(me: dict, provider: str) -> str | None:
    return next(p["key_hint"] for p in me["providers"] if p["id"] == provider)


def test_saved_keys_are_encrypted_and_never_returned(clean, monkeypatch):
    from bookit.service import api, db
    from bookit.service.db import ProviderKey

    accept_all_keys(monkeypatch)
    client = sign_in("a@example.com")
    assert client.get("/api/me").json()["default_provider"] is None
    ant, oai = "sk-ant-api03-" + "x" * 40 + "WXYZ", "sk-proj-" + "z" * 40 + "1234"
    assert client.put("/api/me/keys/anthropic", json={"key": ant}).json()["key_hint"] == "WXYZ"
    assert client.put("/api/me/keys/openai", json={"key": oai}).json()["key_hint"] == "1234"
    me = client.get("/api/me").json()
    assert ant not in str(me) and oai not in str(me)
    assert (key_for(me, "anthropic"), key_for(me, "openai"), key_for(me, "google")) == ("WXYZ", "1234", None)
    assert me["default_provider"] == "anthropic"
    with db.session() as s:
        for row in s.query(ProviderKey):
            assert ant.encode() not in row.key_enc and oai.encode() not in row.key_enc

    monkeypatch.setattr(api, "check_key", lambda provider, key: (False, None))
    assert client.put("/api/me/keys/anthropic", json={"key": "sk-ant-bad-" + "y" * 20}).status_code == 422
    assert key_for(client.get("/api/me").json(), "anthropic") == "WXYZ"  # the old key stays

    assert client.delete("/api/me/keys/anthropic").status_code == 204
    me = client.get("/api/me").json()
    assert key_for(me, "anthropic") is None and me["default_provider"] == "openai"
    assert client.put("/api/me/keys/nope", json={"key": oai}).status_code == 404


def test_a_key_is_never_sent_to_the_wrong_provider(clean, monkeypatch):
    from bookit.service import api

    monkeypatch.setattr(api, "check_key", lambda provider, key: pytest.fail("the key left the server"))
    client = sign_in("a@example.com")
    r = client.put("/api/me/keys/openai", json={"key": "sk-ant-api03-" + "x" * 40})
    assert r.status_code == 422 and "Anthropic" in r.json()["detail"]


def test_choosing_a_provider(clean, monkeypatch):
    from bookit.service import worker

    accept_all_keys(monkeypatch)
    client = sign_in("a@example.com")
    client.put("/api/me/keys/anthropic", json={"key": "sk-ant-api03-" + "a" * 40})
    client.put("/api/me/keys/openai", json={"key": "sk-proj-" + "o" * 40})
    submit = lambda n, **kw: client.post("/api/articles", json={"url": f"{ARTICLE_URL}/{n}", **kw})
    used = lambda r: client.get(f"/api/articles/{r.json()['article']['id']}").json()["job"]["provider"]

    assert used(submit(1)) == "anthropic"
    assert used(submit(2, provider="openai")) == "openai"
    assert client.get("/api/me").json()["default_provider"] == "openai"  # the last one used
    assert used(submit(3)) == "openai"
    assert submit(4, provider="google").status_code == 409
    assert submit(5, provider="nope").status_code == 404

    # A key removed while its article waits in the queue fails with a clear message.
    client.delete("/api/me/keys/anthropic")
    first = worker.claim("test")
    worker.process(first, voice=SineVoice())
    article = next(a for a in client.get("/api/articles?view=library").json() if a["url"].endswith("/1"))
    assert "no Anthropic API key" in client.get(f"/api/articles/{article['id']}").json()["job"]["error"]
    # Trying again can move it to another provider.
    assert client.post(f"/api/articles/{article['id']}/retry", json={"provider": "openai"}).status_code == 200
    assert client.get(f"/api/articles/{article['id']}").json()["job"]["provider"] == "openai"


def test_submitting_with_ai_needs_a_key(clean):
    client = sign_in("a@example.com")
    r = client.post("/api/articles", json={"url": ARTICLE_URL})
    assert r.status_code == 409
    r = client.post("/api/articles", json={"url": ARTICLE_URL, "offline": True})
    assert r.status_code == 200


def test_offline_article_end_to_end(clean, monkeypatch):
    from bookit import pipeline
    from bookit.service import worker

    monkeypatch.setattr(pipeline, "fetch", lambda url: (url, FIXTURE))
    a = sign_in("a@example.com")
    b = sign_in("b@example.com")
    art = a.post("/api/articles", json={"url": ARTICLE_URL + "?utm_source=x", "offline": True}).json()["article"]
    assert art["status"] == "queued" and art["mine"]

    # Others don't see it listed until it's done; a second submission finds the same article.
    assert b.get("/api/articles").json() == []
    assert b.get(f"/api/articles/{art['id']}").json()["job"]["log"] == []
    again = b.post("/api/articles", json={"url": ARTICLE_URL, "offline": True}).json()
    assert again["existing"] and again["article"]["id"] == art["id"]
    # Having asked for it too, they can follow it while it runs.
    assert b.get(f"/api/articles/{art['id']}").json()["status"] == "queued"
    assert [x["id"] for x in b.get("/api/articles?view=library").json()] == [art["id"]]

    job_id = worker.claim("test")
    assert job_id is not None and worker.claim("test") is None
    worker.process(job_id, voice=SineVoice())

    detail = b.get(f"/api/articles/{art['id']}").json()
    assert detail["status"] == "ready", detail["job"]
    assert detail["title"] == "Pods Explained" and detail["author"] == "Jane Writer"
    assert detail["duration_seconds"] > 1 and detail["chapters"]
    assert detail["job"]["status"] == "done" and not detail["job"]["mine"]
    assert any(e["msg"] == "stage: package" for e in a.get(f"/api/articles/{art['id']}").json()["job"]["log"])
    assert [x["id"] for x in b.get("/api/articles").json()] == [art["id"]]

    r = b.get(f"/api/articles/{art['id']}/audio", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100 and r.headers["content-type"] == "audio/mp4"

    assert b.put(f"/api/articles/{art['id']}/progress", json={"position_seconds": 3.5}).status_code == 204
    assert b.get(f"/api/articles/{art['id']}").json()["position_seconds"] == 3.5
    assert a.get(f"/api/articles/{art['id']}").json()["position_seconds"] == 0

    assert b.delete(f"/api/articles/{art['id']}").status_code == 403
    assert a.delete(f"/api/articles/{art['id']}").status_code == 409  # still in b's library
    assert b.patch(f"/api/articles/{art['id']}/mine", json={"in_library": False}).status_code == 204
    assert a.delete(f"/api/articles/{art['id']}").status_code == 204
    assert b.get("/api/articles").json() == []


def test_search_and_popular(clean):
    from datetime import timedelta

    from bookit.service import db
    from bookit.service.db import Article

    clients = [sign_in(f"{n}@example.com") for n in "abc"]
    a, b, c = clients
    with db.session() as s:
        def add(slug, days_ago, status="ready", **kw):
            art = Article(url=f"https://example.com/{slug}", status=status,
                          created_at=db.now() - timedelta(days=days_ago), **kw)
            s.add(art)
            s.flush()
            return str(art.id)

        pods = add("pods", 3, title="Pods Explained", tags=["kubernetes"],
                   chapters=[{"title": "Scheduling", "start": 0, "end": 9,
                              "sections": [{"title": "Node affinity", "start": 4}]}])
        bread = add("bread", 2, title="Baking 100% rye", author="Jane Writer")
        k8s = add("k8s", 1, title="Kubernetes history", blurb="Where pods came from")
        add("hidden", 0, status="failed", title="Kubernetes, unfinished")
        s.commit()

    def ids(**params):
        r = c.get("/api/articles", params=params)
        assert r.status_code == 200
        return [x["id"] for x in r.json()]

    assert ids() == [k8s, bread, pods]
    assert ids(sort="popular") == []

    # Tags, chapter and sub-heading titles are searched, and title matches lead.
    assert ids(q="kubernetes") == [k8s, pods]
    assert ids(q="pods") == [pods, k8s]
    assert ids(q="AFFINITY scheduling") == [pods]
    assert ids(q="jane rye") == [bread]
    assert ids(q="jane kubernetes") == []
    assert ids(q="sections") == []  # a JSON key, not content
    assert ids(q="100%") == [bread] and ids(q="_") == []

    def listen(client, article, seconds, finished=False):
        body = {"position_seconds": seconds, "finished": finished}
        assert client.put(f"/api/articles/{article}/progress", json=body).status_code == 204

    listen(a, pods, 40)
    listen(b, pods, 5, finished=True)
    listen(a, bread, 300)
    listen(a, bread, 600)  # the same person counts once
    listen(b, k8s, 2)  # pressed play and left
    listen(b, pods, 0)  # starting again doesn't undo having listened
    popular = c.get("/api/articles", params={"sort": "popular"}).json()
    assert [(x["id"], x["listeners"]) for x in popular] == [(pods, 2), (bread, 1)]
    assert ids(sort="popular", limit=1) == [pods]


def test_quick_tests_are_private(clean, monkeypatch):
    from bookit import pipeline
    from bookit.service import worker

    monkeypatch.setattr(pipeline, "fetch", lambda url: (url, FIXTURE))
    a, b = sign_in("a@example.com"), sign_in("b@example.com")

    def submit(client, **kw):
        r = client.post("/api/articles", json={"url": ARTICLE_URL, "offline": True, **kw})
        assert r.status_code == 200, r.text
        return r.json()["article"]["id"], r.json()["existing"]

    def ids(client, view):
        return {x["id"] for x in client.get("/api/articles", params={"view": view}).json()}

    quick, _ = submit(a, max_chapters=1)
    worker.process(worker.claim("test"), voice=SineVoice())
    detail = a.get(f"/api/articles/{quick}").json()
    assert detail["status"] == "ready" and detail["max_chapters"] == 1

    # Only its owner can find or open it.
    assert ids(a, "library") == {quick} and ids(a, "shared") == ids(b, "shared") == set()
    for path in ("", "/audio"):
        assert b.get(f"/api/articles/{quick}{path}").status_code == 404
    assert b.put(f"/api/articles/{quick}/progress", json={"position_seconds": 40}).status_code == 404

    # It never stands in for the full article, or for a different test.
    assert submit(a, max_chapters=1) == (quick, True)
    other, existing = submit(a, max_chapters=2)
    assert other != quick and not existing
    theirs, existing = submit(b, max_chapters=1)
    assert theirs != quick and not existing
    full, existing = submit(b)
    assert full not in (quick, other, theirs) and not existing
    assert submit(a) == (full, True)
    while job := worker.claim("test"):
        worker.process(job, voice=SineVoice())
    assert ids(a, "shared") == ids(b, "shared") == {full}
    assert a.get(f"/api/articles/{full}").json()["max_chapters"] is None


def test_library_history_and_read_marks(clean):
    from datetime import timedelta

    from bookit.service import db
    from bookit.service.db import Article

    client = sign_in("a@example.com")
    with db.session() as s:
        arts = [Article(url=f"https://example.com/{n}", status="ready", title=n) for n in ("one", "two", "three")]
        s.add_all(arts)
        s.commit()
        one, two, three = (str(x.id) for x in arts)

    def ids(view):
        return [x["id"] for x in client.get("/api/articles", params={"view": view}).json()]

    def get(article):
        return client.get(f"/api/articles/{article}").json()

    def progress(article, seconds, **kw):
        body = {"position_seconds": seconds, **kw}
        assert client.put(f"/api/articles/{article}/progress", json=body).status_code == 204

    def mine(article, **kw):
        assert client.patch(f"/api/articles/{article}/mine", json=kw).status_code == 204

    assert ids("library") == ids("history") == []
    mine(three, in_library=True)
    progress(one, 5)  # a stray tap
    assert ids("library") == [three] and ids("history") == []
    progress(one, 45)
    progress(two, 60)
    assert ids("library") == [two, one, three] and ids("history") == [two, one]

    # Taking it out sticks while listening goes on, and history keeps it.
    mine(one, in_library=False)
    progress(one, 90)
    assert ids("library") == [two, three] and ids("history") == [one, two]

    # Read marks stay until taken off by hand; marking read isn't listening.
    mine(three, finished=True)
    assert get(three)["finished"] and three not in ids("history")
    progress(two, 100, finished=True)
    progress(two, 10)
    assert get(two)["finished"] and get(two)["position_seconds"] == 10
    mine(two, finished=False)
    assert not get(two)["finished"] and get(two)["position_seconds"] == 10

    # A place reached offline and synced late doesn't replace a newer one.
    progress(two, 77, at=(db.now() - timedelta(hours=1)).isoformat())
    assert get(two)["position_seconds"] == 10
    progress(two, 88, at=(db.now() + timedelta(hours=1)).isoformat())  # a fast clock
    progress(two, 99)
    assert get(two)["position_seconds"] == 99


def test_listening_queue(clean):
    from datetime import timedelta

    from bookit.service import db
    from bookit.service.db import Article, User

    a, b = sign_in("a@example.com"), sign_in("b@example.com")
    with db.session() as s:
        owner = s.query(User).filter_by(username="b@example.com").one().id
        arts = [Article(url=f"https://example.com/{n}", status="ready", title=n, submitted_by=owner,
                        duration_seconds=100, chapters=[{"title": n, "start": 0, "end": 100, "sections": []}])
                for n in ("one", "two", "three")]
        secret = Article(url="https://example.com/t", status="ready", max_chapters=1, submitted_by=owner)
        s.add_all([*arts, secret])
        s.commit()
        one, two, three = (str(x.id) for x in arts)
        hidden = str(secret.id)

    def queue(client=a):
        return [x["id"] for x in client.get("/api/queue").json()]

    def place(article, before=None):
        return a.put(f"/api/queue/{article}", json={"before": before}).status_code

    assert queue() == []
    assert [place(x) for x in (one, two, three)] == [204] * 3
    assert queue() == [one, two, three] and queue(b) == []
    assert a.get("/api/queue").json()[0]["chapters"][0]["title"] == "one"
    assert place(hidden) == 404  # someone else's quick test

    # Moving: to the front, to the end, and next to one that has left.
    place(three, before=one)
    assert queue() == [three, one, two]
    place(three)
    assert queue() == [one, two, three]
    place(one, before=hidden)
    assert queue() == [two, three, one]
    place(one, before=one)
    assert queue() == [two, three, one]

    # Being queued by someone keeps an article from being deleted, but doesn't fill their library.
    assert b.delete(f"/api/articles/{two}").status_code == 409
    assert a.get("/api/articles?view=library").json() == []

    # Listening partway keeps it; finishing it, or marking it read, takes it out.
    a.put(f"/api/articles/{two}/progress", json={"position_seconds": 50})
    assert queue() == [two, three, one]
    a.put(f"/api/articles/{two}/progress", json={"position_seconds": 100, "finished": True})
    assert queue() == [three, one]
    a.patch(f"/api/articles/{three}/mine", json={"finished": True})
    assert queue() == [one]

    # A finish synced late doesn't undo queueing it again afterwards.
    place(two)
    earlier = (db.now() - timedelta(hours=1)).isoformat()
    a.put(f"/api/articles/{two}/progress", json={"position_seconds": 100, "finished": True, "at": earlier})
    assert queue() == [one, two]
    assert a.delete(f"/api/queue/{one}").status_code == 204 and queue() == [two]
    assert a.delete(f"/api/queue/{one}").status_code == 204

    # Adding a link can queue it before there is anything to play.
    new = a.post("/api/articles", json={"url": ARTICLE_URL, "offline": True, "queue": True}).json()["article"]["id"]
    assert queue() == [two, new] and a.get("/api/queue").json()[1]["status"] == "queued"
    place(new, before=two)
    a.post("/api/articles", json={"url": ARTICLE_URL, "offline": True, "queue": True})
    assert queue() == [new, two]  # adding it again leaves it where it is


def test_worker_uses_the_submitters_key(clean, monkeypatch):
    from bookit import pipeline, providers
    from bookit.service import worker

    monkeypatch.setattr(pipeline, "fetch", lambda url: (url, FIXTURE))
    accept_all_keys(monkeypatch)
    seen: list[tuple] = []

    class Rejects:
        def complete(self, req):
            seen.append(req.model)
            raise providers.ProviderError("OpenAI", "auth", 401)

    def connect(provider, api_key=None, **kw):
        seen.append((provider, api_key))
        return Rejects()

    monkeypatch.setattr(providers, "connect", connect)
    a = sign_in("a@example.com")
    b = sign_in("b@example.com")
    a.put("/api/me/keys/openai", json={"key": "sk-proj-" + "a" * 40})
    b.put("/api/me/keys/anthropic", json={"key": "sk-ant-api03-" + "b" * 40})
    b.put("/api/me/keys/openai", json={"key": "sk-proj-" + "b" * 40})
    art = b.post("/api/articles", json={"url": ARTICLE_URL, "provider": "openai"}).json()["article"]

    worker.process(worker.claim("test"), voice=SineVoice())
    assert seen == [("openai", "sk-proj-" + "b" * 40), "gpt-6-luna"]
    detail = b.get(f"/api/articles/{art['id']}").json()
    assert detail["status"] == "failed"
    assert detail["job"]["error"] == "OpenAI rejected the API key. Check it in Settings, then retry."
    assert "sk-proj" not in str(detail)

    # A retry resumes: the page is not fetched again.
    monkeypatch.setattr(pipeline, "fetch", lambda url: pytest.fail("fetched twice"))
    assert b.post(f"/api/articles/{art['id']}/retry", json={"offline": True}).status_code == 200
    worker.process(worker.claim("test"), voice=SineVoice())
    assert b.get(f"/api/articles/{art['id']}").json()["status"] == "ready"


def test_stale_jobs_are_requeued(clean, monkeypatch):
    from datetime import timedelta

    from bookit.service import db, worker
    from bookit.service.db import Job

    client = sign_in("a@example.com")
    client.post("/api/articles", json={"url": ARTICLE_URL, "offline": True})
    job_id = worker.claim("dead-worker")
    with db.session() as s:
        s.get(Job, job_id).heartbeat_at = db.now() - timedelta(hours=1)
        s.commit()
    assert worker.requeue_stale() == 1
    assert worker.claim("test") == job_id


def test_migration_keeps_saved_anthropic_keys(service):
    """Someone who saved a key before other providers existed keeps it."""
    from pathlib import Path as P

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    import bookit.service as pkg
    from bookit.service import crypto, db
    from bookit.service.db import Article, Job, ListeningProgress, ProviderKey, User

    cfg = Config()
    cfg.set_main_option("script_location", str(P(pkg.__file__).parent / "migrations"))
    cfg.set_main_option("sqlalchemy.url", DB_URL)
    user, article = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    with db.engine().begin() as conn:
        conn.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    try:
        command.upgrade(cfg, "0001")
        with db.engine().begin() as conn:
            conn.execute(text("INSERT INTO users (id, email, anthropic_key_enc, anthropic_key_hint) VALUES (:u, 'a@b.c', :k, 'cret')"),
                         {"u": user, "k": crypto.encrypt("sk-ant-secret", user, "anthropic")})
            conn.execute(text("INSERT INTO articles (id, url, status, submitted_by, offline, title, author, site_name, published, blurb, tags, chapters, models, cost_usd)"
                              " VALUES (:a, 'u', 'queued', :u, false, '', '', '', '', '', '[]', '[]', '[]', 0)"), {"a": article, "u": user})
            for job, offline in (("3" * 8, "false"), ("4" * 8, "true")):
                conn.execute(text("INSERT INTO jobs (id, article_id, user_id, status, options, log, cost_usd, attempts)"
                                  " VALUES (:j, :a, :u, 'queued', cast(:o as jsonb), '[]', 0, 0)"),
                             {"j": f"{job}-3333-3333-3333-333333333333", "a": article, "u": user, "o": '{"offline": %s, "max_chapters": 2}' % offline})
            conn.execute(text("INSERT INTO listening_progress (user_id, article_id, position_seconds, finished) VALUES (:u, :a, 50, false)"),
                         {"u": user, "a": article})
        command.upgrade(cfg, "head")
        with db.session() as s:
            row = s.query(ProviderKey).one()
            assert (row.provider, row.hint) == ("anthropic", "cret")
            assert crypto.decrypt(row.key_enc, user, "anthropic") == "sk-ant-secret"
            assert sorted(j.options.get("provider", "") for j in s.query(Job)) == ["", "anthropic"]
            assert s.query(Article).one().max_chapters == 2  # was a quick test
            p = s.query(ListeningProgress).one()
            assert p.listened and p.saved_at and p.position_at and p.position_seconds == 50
            owner = s.query(User).one()  # the email is now the username, with no password yet
            assert (owner.username, owner.password_hash) == ("a@b.c", None)
        command.downgrade(cfg, "0001")
        with db.engine().begin() as conn:
            assert conn.execute(text("SELECT anthropic_key_hint FROM users")).scalar() == "cret"
    finally:
        command.upgrade(cfg, "head")


@pytest.mark.skipif(not S3, reason="set BOOKIT_TEST_S3_* to run against a bucket")
def test_finished_files_live_in_the_bucket(clean, monkeypatch):
    from bookit import pipeline
    from bookit.service import settings, store, worker

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 5000
    monkeypatch.setattr(pipeline, "fetch", lambda url: (url, FIXTURE))
    real_download = pipeline._download_cover

    def cover(url, work, log):
        real_download(url, work, log)
        (work / "cover.png").write_bytes(png)
        return None  # not a real picture, so keep it out of the audio file

    monkeypatch.setattr(pipeline, "_download_cover", cover)
    a = sign_in("a@example.com")
    art = a.post("/api/articles", json={"url": ARTICLE_URL, "offline": True}).json()["article"]
    worker.process(worker.claim("test"), voice=SineVoice())
    detail = a.get(f"/api/articles/{art['id']}").json()
    assert detail["status"] == "ready", detail["job"]

    kept = {o["Key"].split(art["id"])[1] for o in store._list(f"articles/{art['id']}/")}
    assert {"/cover.png", "/work/manifest.json", "/work/adapted/000.json"} <= kept
    assert not any("/work/audio" in k for k in kept) and sum(k.endswith(".m4a") for k in kept) == 1
    work = settings.get_settings().work_root / art["id"]
    assert not work.exists()

    url = f"/api/articles/{art['id']}/audio"
    whole = a.get(url)
    size = len(whole.content)
    assert whole.status_code == 200 and whole.headers["content-type"] == "audio/mp4" and b"ftyp" in whole.content[:12]
    assert whole.headers["accept-ranges"] == "bytes" and int(whole.headers["content-length"]) == size
    part = a.get(url, headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and part.content == whole.content[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{size}"
    assert a.get(url, headers={"Range": "bytes=-50"}).content == whole.content[-50:]
    assert a.get(url, headers={"Range": f"bytes={size}-"}).status_code == 416
    assert a.get(f"/api/articles/{art['id']}/cover").content == png

    # Files from before the bucket was set up still play from disk.
    store.delete(store.article(art["id"]))
    assert a.get(url).status_code == 404
    work.mkdir()
    (work / a_file(art["id"])).write_bytes(whole.content)
    assert a.get(url).content == whole.content

    # Deleting the article empties its part of the bucket.
    store.keep(art["id"], work / a_file(art["id"]))
    assert a.delete(f"/api/articles/{art['id']}").status_code == 204
    assert store._list(f"articles/{art['id']}/") == [] and not work.exists()


def a_file(article_id: str) -> str:
    from bookit.service import db

    with db.session() as s:
        return s.get(db.Article, article_id).audio_file


def test_audio_does_not_hold_a_database_connection(clean, monkeypatch):
    """A stream can stay open for minutes; the pool only has 15 connections."""
    from fastapi.responses import StreamingResponse

    from bookit.service import db, store

    b = sign_in("listener")
    with db.session() as s:
        user = s.query(db.User).one()
        a = db.Article(url=ARTICLE_URL, submitted_by=user.id, status="ready", audio_file="a.m4a")
        s.add(a)
        s.commit()
        article_id = a.id
    held = []

    def body():
        held.append(db.engine().pool.checkedout())
        yield b"audio"

    monkeypatch.setattr(store, "serve", lambda *_: StreamingResponse(body()))
    assert b.get(f"/api/articles/{article_id}/audio").content == b"audio"
    assert held == [0]
