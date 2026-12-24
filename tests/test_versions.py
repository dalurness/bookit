"""Scans and estimates, stopping and continuing work, and versions, end to end with a made-up AI."""

from __future__ import annotations

import json

import pytest

from bookit.estimate import content_hash, estimate
from bookit.llm import load_config
from bookit.models import Block, Chapter, ChapterStats
from test_service import FIXTURE, SineVoice, accept_all_keys, clean, pytestmark, service, sign_in  # noqa: F401

URL = "https://example.com/long"
PAGE = "<html><head><title>Long Read</title></head><body><article><h1>Long Read</h1>" + "".join(
    f"<h2>Part {n}</h2><p>{f'words of part {n} ' * 40}</p>" for n in range(1, 5)
) + "</article></body></html>"


class FakeAI:
    """Answers every stage at a cent a call, and can act after a given rewrite."""

    def __init__(self):
        self.rewrites = 0
        self.after = {}

    def complete(self, req):
        from bookit.providers import Reply

        text = "Fine."
        if req.name == "triage":
            text = json.dumps({"is_article": True, "language": "en", "chapters": [], "notes": ""})
        elif req.name == "listing":
            text = json.dumps({"blurb": "A blurb.", "tags": ["x"]})
        elif req.name.startswith("adapt"):
            self.rewrites += 1
            text = "spoken words here now " * 50
            if self.rewrites in self.after:
                self.after[self.rewrites]()
        return Reply(text=text, model=req.model, usd=0.01)


@pytest.fixture
def world(clean, monkeypatch):  # noqa: F811
    from bookit import pipeline, providers
    from bookit.service import worker

    class World:
        page = PAGE
        ai = FakeAI()
        keys_used: list[str] = []

        def person(self, name, provider="anthropic", key="sk-ant-api03-"):
            c = sign_in(f"{name}@example.com")
            c.put("/api/me/name", json={"name": name})
            assert c.put(f"/api/me/keys/{provider}", json={"key": key + name[0] * 40}).status_code == 200
            return c

        def work(self):
            worker.process(worker.claim("test"), voice=SineVoice())

    w = World()
    w.keys_used = []

    def connect(provider, api_key=None, **kw):
        w.keys_used.append(api_key)
        return w.ai

    accept_all_keys(monkeypatch)
    monkeypatch.setattr(providers, "connect", connect)
    monkeypatch.setattr(pipeline, "fetch", lambda url: (url, w.page))
    monkeypatch.setattr(worker.time, "monotonic", iter(range(0, 10**9, 10)).__next__)  # always due a check
    return w


def detail(c, art):
    return c.get(f"/api/articles/{art['id']}").json()


def submit(c, url=URL, **kw):
    r = c.post("/api/articles", json={"url": url, **kw})
    assert r.status_code == 200, r.text
    return r.json()["article"]


def test_scan_measures_without_spending(world, monkeypatch):
    from bookit import pipeline

    ann = world.person("Ann")
    s = ann.post("/api/scans", json={"url": URL + "?utm_source=x"}).json()
    assert (s["title"], s["chapters"], s["versions"]) == ("Long Read", 4, [])
    assert s["words"] > 600 and not s["few_words"]
    cost = s["estimate"]["costs"][0]
    assert cost["provider"] == "anthropic" and 0 < cost["usd"] < cost["high_usd"] < 0.05
    assert world.keys_used == [] and ann.get("/api/articles?view=library").json() == []
    fewer = ann.get(f"/api/scans/{s['id']}?max_chapters=1").json()["estimate"]
    assert fewer["chapters_total"] == 1 and fewer["costs"][0]["usd"] < cost["usd"]
    assert world.person("Bob").get(f"/api/scans/{s['id']}").status_code == 404

    # Submitting narrates the scanned text, without fetching the page again.
    monkeypatch.setattr(pipeline, "fetch", lambda url: pytest.fail("fetched twice"))
    art = submit(ann, scan_id=s["id"], max_usd=0.5)
    assert art["title"] == "Long Read" and art["words"] == s["words"]
    job = detail(ann, art)["job"]
    assert job["expected_usd"] == cost["usd"] and job["max_usd"] == 0.5
    world.work()
    assert detail(ann, art)["status"] == "ready"
    assert ann.post("/api/articles", json={"url": "https://example.com/other", "scan_id": s["id"]}).status_code == 422


def test_scan_reports_unreadable_pages(world, monkeypatch):
    import httpx

    from bookit import pipeline

    def refuse(url):
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("no", request=req, response=httpx.Response(403, request=req))

    monkeypatch.setattr(pipeline, "fetch", refuse)
    r = world.person("Ann").post("/api/scans", json={"url": URL})
    assert r.status_code == 422 and "answered 403" in r.json()["detail"]


def test_stop_then_someone_else_continues(world):
    ann, bob = world.person("Ann"), world.person("Bob", "openai", "sk-proj-")
    art = submit(ann)
    assert bob.post(f"/api/articles/{art['id']}/cancel").status_code == 403
    # Ann stops it during the second chapter; that chapter is paid for, so it is kept.
    world.ai.after[2] = lambda: ann.post(f"/api/articles/{art['id']}/cancel")
    world.work()

    d = detail(ann, art)
    assert (d["status"], d["job"]["status"], d["chapters_done"], d["chapters_total"]) == ("stopped", "stopped", 2, 4)
    assert d["job"]["cost_usd"] == 0.03 and d["cost_usd"] == 0.03  # triage and two chapters
    assert ann.get("/api/articles").json() == []

    # Bob finds it, sees what is left to pay, and finishes it with his own key.
    assert [x["id"] for x in bob.get("/api/articles?view=unfinished").json()] == [art["id"]]
    left = detail(bob, art)["remaining"]
    assert (left["chapters_done"], left["chapters_total"]) == (2, 4) and left["costs"][0]["provider"] == "openai"
    assert bob.post(f"/api/articles/{art['id']}/retry", json={"offline": True}).status_code == 403
    assert bob.post(f"/api/articles/{art['id']}/retry", json={"provider": "openai"}).status_code == 200
    world.work()

    d = detail(bob, art)
    assert d["status"] == "ready" and world.ai.rewrites == 4
    assert [k[:6] for k in world.keys_used] == ["sk-ant", "sk-pro"]
    assert d["job"]["cost_usd"] == 0.03 and d["cost_usd"] == 0.06  # Bob's own share, and the total
    assert [(c["name"], c["me"], c["chapters"], c["provider"]) for c in d["credits"]] == [
        ("Ann", False, 2, "Anthropic"), ("Bob", True, 2, "OpenAI")]
    assert "example.com" not in json.dumps(d["credits"])
    assert bob.get("/api/articles?view=unfinished").json() == []
    ann.patch(f"/api/articles/{art['id']}/mine", json={"in_library": False})
    bob.patch(f"/api/articles/{art['id']}/mine", json={"in_library": False})
    assert ann.delete(f"/api/articles/{art['id']}").status_code == 409  # Bob paid for half


def test_cancel_while_waiting(world):
    from bookit.service import worker

    ann, bob = world.person("Ann"), world.person("Bob")
    art = submit(ann)
    assert ann.post(f"/api/articles/{art['id']}/cancel").status_code == 204
    assert detail(ann, art)["status"] == "stopped" and worker.claim("test") is None
    assert ann.post(f"/api/articles/{art['id']}/cancel").status_code == 409
    # Nothing was done, so there is nothing to offer anyone else.
    assert bob.get(f"/api/articles/{art['id']}").status_code == 404
    assert bob.get("/api/articles?view=unfinished").json() == []


def test_spending_limit_stops_and_covers_one_run(world):
    ann = world.person("Ann")
    art = submit(ann, max_usd=0.02)
    world.work()
    d = detail(ann, art)
    assert d["status"] == "stopped" and "$0.02 spending limit" in d["job"]["error"]
    assert d["chapters_done"] == 1 and d["job"]["cost_usd"] == 0.02
    # Continuing gets a fresh limit, not one that is already used up.
    ann.post(f"/api/articles/{art['id']}/retry", json={"max_usd": 0.05})
    world.work()
    assert detail(ann, art)["status"] == "ready"


def test_versions_of_one_page(world):
    ann, bob = world.person("Ann"), world.person("Bob")
    first = submit(ann)
    world.work()
    bob.put(f"/api/articles/{first['id']}/progress", json={"position_seconds": 40})
    assert ann.post("/api/articles", json={"url": URL}).json()["existing"]

    world.page = PAGE.replace("Part 4", "A new ending")
    s = bob.post("/api/scans", json={"url": URL}).json()
    assert [(v["id"], v["same_text"]) for v in s["versions"]] == [(first["id"], False)]
    second = submit(bob, new_version=True, scan_id=s["id"])
    assert second["id"] != first["id"]
    world.work()

    # Listed once: the newest, unless you have listened to another version.
    [mine], [bobs] = ann.get("/api/articles").json(), bob.get("/api/articles").json()
    assert (mine["id"], mine["versions"], bobs["id"]) == (second["id"], 2, first["id"])
    popular = ann.get("/api/articles?sort=popular").json()
    assert [(x["id"], x["listeners"]) for x in popular] == [(second["id"], 1)]
    [this, other] = detail(ann, second)["all_versions"]
    assert this["id"] == second["id"] and other["id"] == first["id"] and other["same_text"] is False and other["credits"][0]["name"] == "Ann"
    # Each has its own audio, and deleting one leaves the other.
    assert ann.get(f"/api/articles/{first['id']}/audio").status_code == 200
    assert bob.delete(f"/api/articles/{second['id']}").status_code == 204
    assert ann.get("/api/articles").json()[0]["id"] == first["id"]


def test_quick_tests_are_not_versions(world):
    ann, bob = world.person("Ann"), world.person("Bob")
    quick = submit(ann, max_chapters=2)
    world.ai.after[1] = lambda: ann.post(f"/api/articles/{quick['id']}/cancel")
    world.work()
    assert detail(ann, quick)["chapters_done"] == 1
    assert bob.get(f"/api/articles/{quick['id']}").status_code == 404
    assert bob.get("/api/articles?view=unfinished").json() == []
    assert bob.post("/api/scans", json={"url": URL}).json()["versions"] == []


def test_estimates_learn_from_finished_jobs(world):
    from bookit.service import db
    from bookit.service.db import Job

    ann = world.person("Ann")
    before = ann.post("/api/scans", json={"url": URL}).json()["estimate"]["costs"][0]["usd"]
    art = submit(ann)
    with db.session() as s:
        first = s.query(Job).one()
        for _ in range(3):
            s.add(Job(article_id=first.article_id, user_id=first.user_id, status="done", finished_at=db.now(),
                      cost_usd=0.2, options={"provider": "anthropic", "estimate_usd": 0.1}))
        s.commit()
    after = ann.post("/api/scans", json={"url": URL}).json()["estimate"]["costs"][0]["usd"]
    assert after == pytest.approx(2 * before, rel=0.05) and art


def test_estimate_matches_a_measured_run():
    """The Kubernetes article's first chapters: $0.0583 on Claude on 2026-12-23, 14.5 minutes of audio."""
    chapters = [
        Chapter(index=i, title="t", blocks=[Block(kind="paragraph", text="x" * chars)], stats=stats)
        for i, (chars, stats) in enumerate([
            (3268, ChapterStats(words=555, prose_words=453, code_blocks=0, tables=0, images=0, interactive=1)),
            (3680, ChapterStats(words=624, prose_words=617, code_blocks=1, tables=1, images=0)),
            (5920, ChapterStats(words=853, prose_words=670, code_blocks=3, tables=0, images=0, interactive=1)),
        ])
    ]
    est = estimate(chapters, load_config(), "anthropic")
    assert est.usd == pytest.approx(0.0583, rel=0.1)
    assert est.audio_seconds == pytest.approx(870, rel=0.1)
    done = estimate(chapters, load_config(), "anthropic", done={0, 1})
    assert done.chapters_done == 2 and done.usd < est.usd / 2
    assert content_hash(chapters[0].blocks) != content_hash(chapters[1].blocks)


def test_a_worker_told_to_exit_puts_its_job_back(world):
    import threading

    from bookit.service import settings, worker

    ann = world.person("Ann")
    art = submit(ann)
    stopping = threading.Event()
    world.ai.after[2] = stopping.set
    worker.process(worker.claim("old"), voice=SineVoice(), stopping=stopping)
    d = detail(ann, art)
    assert (d["status"], d["chapters_done"]) == ("queued", 2)
    world.work()
    d = detail(ann, art)
    assert d["status"] == "ready" and world.ai.rewrites == 4 and d["credits"][0]["chapters"] == 4
    work = settings.get_settings().work_root / art["id"]
    assert not (work / "audio").exists()  # only the finished file is kept
    assert ann.get(f"/api/articles/{art['id']}/audio").status_code == 200


def test_a_worker_that_dies_loses_only_the_chapter_it_was_on(world):
    from datetime import timedelta

    from bookit.service import db, worker
    from bookit.service.db import Job

    ann = world.person("Ann")
    art = submit(ann)

    def die():
        raise SystemExit

    world.ai.after[3] = die
    with pytest.raises(SystemExit):
        world.work()
    with db.session() as s:
        s.query(Job).one().heartbeat_at = db.now() - timedelta(hours=1)
        s.commit()
    assert worker.requeue_stale() == 1
    world.work()
    d = detail(ann, art)
    assert d["status"] == "ready" and world.ai.rewrites == 5  # 1, 2, the lost 3, then 3 and 4


def test_a_store_that_is_away_never_loses_or_restarts_work(world, monkeypatch):
    from test_service import S3
    if not S3:
        pytest.skip("needs a bucket")
    from botocore.exceptions import EndpointConnectionError

    from bookit.service import store

    def away(*a, **kw):
        raise EndpointConnectionError(endpoint_url="http://garage")

    monkeypatch.setattr(store.time, "sleep", lambda s: None)
    ann = world.person("Ann")
    art = submit(ann)
    # Gone for one save in the middle: the next one catches up.
    save, calls = store.Work.save, []
    monkeypatch.setattr(store.Work, "save", lambda w: (calls.append(1), away() if len(calls) == 6 else save(w)))
    world.ai.after[2] = lambda: ann.post(f"/api/articles/{art['id']}/cancel")
    world.work()
    d = detail(ann, art)
    assert (d["status"], d["chapters_done"], d["remaining"]["chapters_done"]) == ("stopped", 2, 2)
    # Gone when a run starts: it fails, and what was done before stays.
    download = store._download
    ann.post(f"/api/articles/{art['id']}/retry")
    monkeypatch.setattr(store, "_download", away)
    world.work()
    monkeypatch.setattr(store, "_download", download)
    d = detail(ann, art)
    assert (d["status"], d["chapters_done"], d["remaining"]["chapters_done"]) == ("failed", 2, 2)
    ann.post(f"/api/articles/{art['id']}/retry")
    world.work()
    assert detail(ann, art)["status"] == "ready" and world.ai.rewrites == 4
