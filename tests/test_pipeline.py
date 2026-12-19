from pathlib import Path

import pytest

from bookit import chapters, speech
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
