from pathlib import Path

import pytest

from bookit import chapters, fetch, speech
from bookit.extract import extract
from bookit.fetch import FetchError, _check_public_host, normalize_url
from bookit.llm import Call, Ledger, Router, load_config
from bookit.models import Block

FIXTURE = (Path(__file__).parent / "fixtures" / "sample.html").read_text()


def test_extract_keeps_structure_and_metadata():
    ex = extract(FIXTURE, "https://example.com/pods")
    assert ex.metadata.title == "Pods Explained"
    assert ex.metadata.author == "Jane Writer"
    assert ex.metadata.date == "2026-11-02"
    kinds = [b.kind for b in ex.blocks]
    assert kinds[0] == "paragraph"  # the H1 repeating the title is dropped
    for kind in ("heading", "list", "image", "code", "table", "quote"):
        assert kind in kinds
    img = next(b for b in ex.blocks if b.kind == "image")
    assert img.caption == "Figure 1: a pod with a sidecar"
    code = next(b for b in ex.blocks if b.kind == "code")
    assert code.language == "yaml" and "kind: Pod" in code.text
    table = next(b for b in ex.blocks if b.kind == "table")
    assert table.rows[0] == ["Type", "Reach"]
    # nav and footer are not part of the article
    assert not any("Subscribe" in b.text or "Copyright" in b.text for b in ex.blocks)


def test_extract_drops_hidden_tooltips_and_keeps_spacing():
    html = (
        "<html><head><title>T</title></head><body><article><h1>T</h1>"
        + "<p><strong>Kubernetes</strong> runs an <span>Orchestrator<span role='tooltip' hidden>Glossary text</span></span>. "
        + "Run <code>kubectl get pods</code> to see them.</p>"
        + "<pre><div><span class='select-none'>1</span>a: 1</div><div><span class='select-none'>2</span>b: 2</div></pre>"
        + "<p>" + "filler words here " * 120 + "</p></article></body></html>"
    )
    ex = extract(html, "https://example.com/t")
    para = ex.blocks[0].text
    assert para.startswith("Kubernetes runs an Orchestrator.")
    assert "Glossary" not in para
    assert "kubectl get pods to see them" in para
    code = next(b for b in ex.blocks if b.kind == "code")
    assert code.text.split("\n") == ["a: 1", "b: 2"]


def test_chapters_split_at_repeated_level_not_lone_h1():
    blocks = [
        Block(kind="heading", text="Big title", level=1),
        Block(kind="paragraph", text="intro words"),
        Block(kind="heading", text="One", level=2),
        Block(kind="paragraph", text="a"),
        Block(kind="heading", text="Sub", level=3),
        Block(kind="code", text="x = 1"),
        Block(kind="heading", text="Two", level=2),
        Block(kind="paragraph", text="b"),
    ]
    chs = chapters.split(blocks, "Big title")
    assert [c.title for c in chs] == ["Introduction", "One", "Two"]
    assert chs[1].stats.code_blocks == 1
    assert chapters.heuristic_complexity(chs[1]) == "dense"
    assert chapters.heuristic_complexity(chs[2]) == "plain"


def test_long_chapter_is_cut_into_parts():
    blocks = [Block(kind="paragraph", text="word " * 400) for _ in range(10)]
    chs = chapters.split(blocks, "Essay")
    assert len(chs) > 1
    assert chs[0].title == "Essay, part 1"


def test_speech_normalize():
    assert speech.normalize("See https://www.example.com/a/b, e.g. pods -> nodes") == (
        "See a link to example.com, for example, pods to nodes"
    )


def test_normalize_url_strips_tracking():
    assert normalize_url("https://Example.com/a?utm_source=x&id=3#frag") == "https://example.com/a?id=3"


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://10.0.0.204/", "http://169.254.169.254/latest", "http://[::1]/"])
def test_private_hosts_are_refused(url):
    with pytest.raises(FetchError):
        _check_public_host(url)


def _no_lookup(host, port):
    raise fetch.socket.gaierror("no such name")


@pytest.mark.parametrize("proxies", [{}, {"no": "localhost"}, {"https": "http://proxy:3128"}])
def test_a_name_that_does_not_resolve_is_refused(monkeypatch, proxies):
    """The connection would look the name up again, and could be given a private address."""
    monkeypatch.setattr(fetch, "getproxies", lambda: proxies)
    monkeypatch.setattr(fetch.socket, "getaddrinfo", _no_lookup)
    monkeypatch.setattr(fetch.httpx.Client, "get", lambda *a, **k: pytest.fail("connected without a checked address"))
    with pytest.raises(FetchError, match="could not find"):
        fetch.fetch("http://rebind.example/")


def test_a_host_that_skips_the_proxy_is_still_checked(monkeypatch):
    monkeypatch.setattr(fetch, "getproxies", lambda: {"http": "http://proxy:3128"})
    monkeypatch.setattr(fetch, "proxy_bypass", lambda host: True)
    monkeypatch.setattr(fetch.socket, "getaddrinfo", _no_lookup)
    with pytest.raises(FetchError, match="could not find"):
        _check_public_host("http://rebind.example/")


def test_a_proxy_looks_names_up_itself(monkeypatch):
    monkeypatch.setattr(fetch, "getproxies", lambda: {"http": "http://proxy:3128"})
    monkeypatch.setattr(fetch, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(fetch.socket, "getaddrinfo", _no_lookup)
    url = "http://site.example/"
    assert fetch._pinned(url, _check_public_host(url)) == (url, {})


def test_ledger_prices_and_budget():
    config = load_config()
    ledger = Ledger(budget_usd=0.01)
    router = Router(config, ledger)
    call = Call(stage="adapt_dense", model="claude-sonnet-5-5", input_tokens=1_000, output_tokens=1_000)
    assert router._cost("claude-sonnet-5-5", call) == pytest.approx(0.012)
    call.usd = 0.012
    ledger.calls.append(call)
    from bookit.llm import BudgetExceeded

    with pytest.raises(BudgetExceeded):
        ledger.check()


def test_section_markers_are_not_spoken():
    text = "First part.\n\n[[section: Probes]]\n\nSecond part."
    assert speech.segments(text) == [("speak", "First part."), ("section", "Probes"), ("speak", "Second part.")]


def test_model_markers_get_their_own_paragraph():
    from bookit.ai_stages import clean_narration, spoken_words

    out = clean_narration("Intro text.\n[[section: Liveness]]\nMore text.")
    assert "\n\n[[section: Liveness]]\n\n" in out
    assert spoken_words(out) == 4


_FILLER = "<p>" + "filler words here " * 120 + "</p>"


def test_widgets_become_interactive_blocks():
    html = (
        "<html><head><title>T</title></head><body><article><h1>T</h1>"
        "<section><div class='group'><h2>Pods</h2><button>Copy link</button></div>"
        "<p>Try being the bad luck. Kill pods and watch it recover.</p>"
        "<div class='widget'><p>Desired state vs reality</p><div><span>replicas: 3</span>"
        "<button>reset</button></div><div>node-1</div><div>Click a pod to delete it.</div></div>"
        "<p>Time is compressed.</p>"
        "<figure><button>Copy</button><pre>kubectl get pods</pre></figure>"
        + _FILLER
        + "</section></article></body></html>"
    )
    ex = extract(html, "https://example.com/t")
    kinds = [b.kind for b in ex.blocks]
    assert kinds.count("interactive") == 1  # neither the heading link nor the code viewer
    widget = next(b for b in ex.blocks if b.kind == "interactive")
    assert widget.items == ["Desired state vs reality", "replicas: 3", "node-1", "Click a pod to delete it."]
    assert widget.steps is None
    assert ex.blocks[0] == Block(kind="heading", text="Pods", level=2)
    assert any(b.kind == "code" for b in ex.blocks)


def test_step_through_demo_records_its_step_count():
    html = (
        "<html><head><title>T</title></head><body><article><h1>T</h1><section>"
        "<p>Here is the flow.</p><p>Follow along.</p>"
        "<div><h3>Who does what</h3><pre>kind: Deployment</pre>"
        "<div aria-live='polite'>kubectl turns the YAML into a request.</div>"
        "<button title='Previous'>Prev</button><button title='Next'>Next</button>"
        "<span>1<!-- --> / <!-- -->8</span></div>"
        + _FILLER
        + "</section></article></body></html>"
    )
    ex = extract(html, "https://example.com/t")
    widget = next(b for b in ex.blocks if b.kind == "interactive")
    assert (widget.step, widget.steps) == (1, 8)
    assert "1 / 8" not in " ".join(widget.items)
    # The code inside the demo is still a code block, right after it.
    i = ex.blocks.index(widget)
    assert ex.blocks[i + 1].kind == "code"
    rendered = chapters.render([widget])
    assert "only step 1 of 8" in rendered and rendered.endswith("[END INTERACTIVE DEMO]")
    ch = chapters.split(ex.blocks, "T")[0]
    assert ch.stats.interactive == 1 and chapters.heuristic_complexity(ch) == "dense"


def test_pronunciations_are_fixed():
    assert speech.normalize("Run kubectl get pods. Kubectl talks to etcd.") == (
        "Run kube control get pods. kube control talks to et see dee."
    )


def test_an_image_the_provider_cannot_use_is_skipped(tmp_path, monkeypatch):
    from bookit import ai_stages, pipeline
    from bookit.providers import ProviderError

    page = tmp_path / "page.html"
    page.write_text(FIXTURE)
    monkeypatch.setattr(ai_stages, "triage", lambda router, meta, chs: ai_stages.heuristic_triage(chs))
    error = ProviderError("OpenAI", "request", 400, "unsupported image")

    def describe(*args):
        raise error

    monkeypatch.setattr(ai_stages, "describe_image", describe)
    log: list[str] = []
    opts = pipeline.Options(source=str(page), url="https://example.com/pods", work_root=tmp_path, stop_after="images", log=log.append)
    work = pipeline.run(opts)
    assert (work / "images.json").read_text() == "{}"
    assert any("skipping that image" in line for line in log)

    # Anything else, such as a rejected key, still stops the run.
    error = ProviderError("OpenAI", "auth", 401)
    opts.redo = "images"
    with pytest.raises(ProviderError):
        pipeline.run(opts)


def test_pages_are_fetched_from_the_address_that_was_checked(monkeypatch):
    import httpx

    seen = []

    def answer(request):
        seen.append((str(request.url), request.headers["host"], request.extensions["sni_hostname"]))
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new?x=1"})
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<p>hi</p>")

    client = httpx.Client
    monkeypatch.setattr(fetch, "getproxies", lambda: {})
    monkeypatch.setattr(fetch.socket, "getaddrinfo", lambda host, port: [(0, 0, 0, "", ("93.184.215.14", 0))])
    monkeypatch.setattr(fetch.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(answer), **kw))
    assert fetch.fetch("https://example.com/old") == ("https://example.com/new?x=1", "<p>hi</p>")
    assert seen == [
        ("https://93.184.215.14/old", "example.com", "example.com"),
        ("https://93.184.215.14/new?x=1", "example.com", "example.com"),
    ]
