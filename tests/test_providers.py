"""Each provider's real SDK against a local server, so the requests and the
parsing are tested without a key or the network."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from bookit import providers
from bookit.llm import Ledger, Router, load_config
from bookit.providers import OutputTruncated, ProviderError

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}
ANSWER = '{"a": "b"}'

REPLIES = {
    "anthropic": {
        "id": "m", "type": "message", "role": "assistant", "model": "claude-x", "stop_reason": "end_turn",
        "content": [{"type": "text", "text": ANSWER}],
        "usage": {"input_tokens": 600, "output_tokens": 50, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 100},
    },
    "openai": {
        "id": "r", "object": "response", "created_at": 0, "model": "gpt-x", "status": "completed",
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "output": [{"type": "message", "id": "o", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": ANSWER, "annotations": []}]}],
        "usage": {"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050,
                  "input_tokens_details": {"cached_tokens": 300, "cache_write_tokens": 100},
                  "output_tokens_details": {"reasoning_tokens": 20}},
    },
    "xai": {  # no cache_write_tokens; reports its charge in ten-billionths of a dollar
        "id": "r", "object": "response", "created_at": 0, "model": "grok-x", "status": "completed",
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "output": [{"type": "message", "id": "o", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": ANSWER, "annotations": []}]}],
        "usage": {"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050, "cost_in_usd_ticks": 123_000_000,
                  "input_tokens_details": {"cached_tokens": 300}, "output_tokens_details": {"reasoning_tokens": 20}},
    },
    "openrouter": {
        "id": "c", "object": "chat.completion", "created": 0, "model": "anthropic/x",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": ANSWER}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050, "cost": 0.0123,
                  "prompt_tokens_details": {"cached_tokens": 300, "cache_write_tokens": 100}},
    },
    "google": {
        "id": "i", "status": "completed", "model": "gemini-x",
        "steps": [{"type": "model_output", "content": [{"type": "text", "text": ANSWER}]}],
        "usage": {"total_input_tokens": 1000, "total_output_tokens": 30, "total_thought_tokens": 20,
                  "total_cached_tokens": 300, "total_tokens": 1050},
    },
}


@pytest.fixture
def server(monkeypatch):
    """Answers every request with server.reply and records what was asked."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            srv.seen.append((self.path, dict(self.headers), body))
            status, reply = srv.reply
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    srv.seen, srv.reply = [], (200, {})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    monkeypatch.setenv("OPENAI_BASE_URL", url)
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", url)
    monkeypatch.setattr(providers.OpenRouterAdapter, "base_url", url)
    monkeypatch.setattr(providers.GrokAdapter, "base_url", url)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield srv
    srv.shutdown()


def ask(provider, retries=0, **kw):
    req = providers.Request(name="triage", model="some-model", system=["Rules", "Outline"], text="Hello", **kw)
    return providers.connect(provider, "test-key-123", timeout=5, retries=retries).complete(req)


@pytest.mark.parametrize("provider", list(providers.PROVIDERS))
def test_answer_and_token_counts(server, provider):
    server.reply = (200, REPLIES[provider])
    reply = ask(provider, schema=SCHEMA, cache_system=True, max_tokens=500)
    assert reply.text == ANSWER
    # 1,000 tokens in, 300 of them cached; Gemini and Grok don't report cache writes.
    written = 0 if provider in ("google", "xai") else 100
    assert (reply.input_tokens, reply.cache_read_tokens, reply.cache_write_tokens) == (700 - written, 300, written)
    assert reply.output_tokens == 50  # thinking included
    assert reply.usd == (0.0123 if provider in ("openrouter", "xai") else None)
    path, headers, body = server.seen[0]
    assert "test-key-123" in str(headers) and "test-key-123" not in path + json.dumps(body)
    assert body["model"] == "some-model"
    sent = json.dumps(body)
    assert "Rules" in sent and "Outline" in sent and "Hello" in sent and "additionalProperties" in sent


def test_openai_request(server):
    server.reply = (200, REPLIES["openai"])
    ask("openai", schema=SCHEMA, image_url="https://example.com/a.png", max_tokens=500)
    path, _, body = server.seen[0]
    assert path == "/responses" and body["store"] is False
    assert body["instructions"] == "Rules\n\nOutline"
    assert body["reasoning"] == {"effort": "low"} and body["max_output_tokens"] == 500
    assert body["text"]["format"] == {"type": "json_schema", "name": "triage", "schema": SCHEMA, "strict": True}
    assert body["input"][0]["content"][0]["image_url"] == "https://example.com/a.png"


def test_google_request_sends_image_bytes(server, monkeypatch):
    monkeypatch.setattr(providers, "get_public", lambda url, accept: ("image/png; x=y", b"PNG"))
    server.reply = (200, REPLIES["google"])
    ask("google", schema=SCHEMA, image_url="https://example.com/a.png", max_tokens=500)
    path, _, body = server.seen[0]
    assert path.endswith("/interactions") and body["store"] is False
    assert body["system_instruction"] == "Rules\n\nOutline"
    assert body["generation_config"] == {"thinking_level": "low", "max_output_tokens": 500}
    assert body["response_format"] == {"type": "text", "mime_type": "application/json", "schema": SCHEMA}
    assert body["input"][0]["content"][0] == {"type": "image", "mime_type": "image/png", "data": "UE5H"}


def test_openrouter_request(server):
    server.reply = (200, REPLIES["openrouter"])
    ask("openrouter", schema=SCHEMA, image_url="https://example.com/a.png")
    path, _, body = server.seen[0]
    assert path == "/chat/completions"
    assert body["reasoning"] == {"effort": "low"} and body["provider"] == {"require_parameters": True}
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["messages"][1]["content"][1]["image_url"]["url"] == "https://example.com/a.png"


@pytest.mark.parametrize("provider,variable", [("openrouter", "OPENROUTER_API_KEY"), ("xai", "XAI_API_KEY")])
def test_others_never_use_the_openai_key(monkeypatch, provider, variable):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.delenv(variable, raising=False)
    with pytest.raises(ValueError, match=variable):
        providers.connect(provider)


def test_grok_request_and_key_check(server):
    server.reply = (200, REPLIES["xai"])
    ask("xai", image_url="https://example.com/a.png")
    path, _, body = server.seen[0]
    assert path == "/responses" and body["store"] is False and "instructions" not in body
    assert body["input"][0] == {"role": "system", "content": "Rules\n\nOutline"}

    grok = providers.connect("xai", "test-key-123", timeout=5, retries=0)
    server.reply = (400, {"code": "invalid-argument", "error": "Incorrect API key provided."})  # as the real API answers
    for call in (grok.verify, lambda: ask("xai")):
        with pytest.raises(ProviderError) as e:
            call()
        assert e.value.kind == "auth"
    server.reply = (200, {"api_key_blocked": False, "api_key_disabled": False})
    grok.verify()
    server.reply = (200, {"api_key_blocked": False, "api_key_disabled": True})
    with pytest.raises(ProviderError):
        grok.verify()


@pytest.mark.parametrize("provider", list(providers.PROVIDERS))
@pytest.mark.parametrize("status,kind", [(401, "auth"), (403, "denied"), (429, "limit"), (400, "request"), (500, "server")])
def test_errors_are_translated(server, provider, status, kind):
    server.reply = (status, {"error": {"code": status, "type": "x", "message": "because"}})
    for call in (lambda: ask(provider), providers.connect(provider, "test-key-123", timeout=5, retries=0).verify):
        with pytest.raises(ProviderError) as e:
            call()
        assert e.value.kind == kind and providers.PROVIDERS[provider].label in str(e.value)
        assert "test-key-123" not in str(e.value)


def test_google_bad_key_is_a_400(server):
    server.reply = (400, {"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT",
                                    "details": [{"reason": "API_KEY_INVALID"}]}})
    for call in (lambda: ask("google"), providers.connect("google", "test-key-123", timeout=5, retries=0).verify):
        with pytest.raises(ProviderError) as e:
            call()
        assert e.value.kind == "auth"


@pytest.mark.parametrize("provider", list(providers.PROVIDERS))
def test_unreachable(server, provider):
    server.shutdown()
    server.server_close()
    with pytest.raises(ProviderError) as e:
        ask(provider)
    assert e.value.kind == "unreachable"


@pytest.mark.parametrize("provider,change", [
    ("anthropic", {"stop_reason": "max_tokens"}),
    ("openai", {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}),
    ("xai", {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}),
    ("openrouter", {"choices": [{**REPLIES["openrouter"]["choices"][0], "finish_reason": "length"}]}),
    ("google", {"status": "incomplete"}),
])
def test_a_cut_off_answer_is_an_error(server, provider, change):
    server.reply = (200, {**REPLIES[provider], **change})
    with pytest.raises(OutputTruncated):
        ask(provider)


def test_openrouter_error_inside_a_200(server):
    server.reply = (200, {"error": {"code": 402, "message": "Insufficient credits"}})
    with pytest.raises(ProviderError) as e:
        ask("openrouter")
    assert e.value.kind == "limit"


def test_every_provider_has_priced_models():
    config = load_config()
    assert set(config["providers"]) == set(providers.PROVIDERS)
    for tiers in config["providers"].values():
        assert set(tiers) == {"light", "strong"}
        assert all(m in config["prices"] for m in tiers.values())


def test_router_resolves_tiers_and_counts_cost(server):
    server.reply = (200, REPLIES["openai"])
    ledger = Ledger(budget_usd=1)
    router = Router(load_config(), ledger, "openai", api_key="k" * 20)
    assert router.complete("adapt_plain", ["sys"], "text") == (ANSWER, "gpt-6-luna")
    assert router.complete("adapt_plain", ["sys"], "text", model="strong")[1] == "gpt-6.1-terra"
    # 600 in, 300 cached, 100 written, 50 out at gpt-6.1-terra's rates.
    assert ledger.calls[1].usd == pytest.approx((600 * 1 + 300 * 0.05 + 100 * 1.25 + 50 * 5) / 1e6)

    server.reply = (200, REPLIES["openrouter"])
    router = Router(load_config(), ledger, "openrouter", api_key="k" * 20)
    router.complete("listing", "sys", "text")
    assert ledger.calls[2].usd == 0.0123  # what OpenRouter says it charged


def test_custom_config_keeps_the_default_providers(tmp_path):
    path = tmp_path / "my.toml"
    path.write_text('[providers.openrouter]\nlight = "openai/gpt-6-luna"\nstrong = "google/gemini-helium"\n')
    config = load_config(path)
    assert config["providers"]["openrouter"]["strong"] == "google/gemini-helium"
    assert config["providers"]["anthropic"]["strong"] == "claude-sonnet-5-5"


def test_provider_of_key():
    assert providers.provider_of_key("sk-ant-api03-x") == "anthropic"
    assert providers.provider_of_key("sk-or-v1-x") == "openrouter"
    assert providers.provider_of_key("xai-x") == "xai"
    assert providers.provider_of_key("AIzaX") == "google"
    assert providers.provider_of_key("sk-proj-x") is None
