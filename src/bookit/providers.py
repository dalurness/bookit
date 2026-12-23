"""The AI providers Bookit can use, behind one small interface.

Each adapter turns a Request into one call with that provider's own SDK and
returns a Reply. Provider errors are translated to ProviderError, so nothing
outside this file needs to know which SDK was used. SDKs are imported when an
adapter is created: a run only loads the one it uses.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .fetch import get_public

TIMEOUT = 600.0  # seconds; a long chapter can take minutes
MAX_RETRIES = 2


class ModelRefused(Exception):
    """The model or its safety filter declined the request."""


class OutputTruncated(Exception):
    """The answer hit the stage's max_tokens."""


Kind = Literal["auth", "denied", "limit", "request", "server", "unreachable"]


class ProviderError(Exception):
    def __init__(self, label: str, kind: Kind, status: int | None = None, detail: str = ""):
        self.label, self.kind, self.status, self.detail = label, kind, status, detail
        super().__init__(self._message())

    def _message(self) -> str:
        match self.kind:
            case "auth":
                return f"{self.label} rejected the API key."
            case "denied":
                return f"{self.label} refused the request ({self.status}): {self.detail}"
            case "limit":
                return f"{self.label} rate limit or spending limit reached. Retry later, or check your balance there."
            case "unreachable":
                return f"Couldn't reach {self.label}. Retry later."
        return f"{self.label} error {self.status or ''}: {self.detail}".replace(" :", ":")


def _kind(status: int | None) -> Kind:
    match status:
        case 401:
            return "auth"
        case 403:
            return "denied"
        case 402 | 429:
            return "limit"
        case 400 | 404 | 413 | 422:
            return "request"
    return "server"


@dataclass
class Request:
    name: str  # the pipeline stage
    model: str
    system: list[str]
    text: str
    image_url: str | None = None
    schema: dict[str, Any] | None = None  # the reply must be JSON matching this
    effort: str = "low"
    max_tokens: int = 16000
    cache_system: bool = False  # the same system prompt will be sent again soon


@dataclass
class Reply:
    text: str
    model: str
    input_tokens: int = 0  # not counting cache reads and writes
    output_tokens: int = 0  # including thinking
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    usd: float | None = None  # what the provider says it charged, if it says


class Adapter(Protocol):
    def complete(self, req: Request) -> Reply: ...

    def verify(self) -> None:
        """Raise ProviderError unless the key is accepted. Free of charge."""


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    keys_url: str  # where a user creates a key
    placeholder: str  # what a key looks like
    prefixes: tuple[str, ...] = field(default=())  # only listed when no other provider's keys start this way
    note: str = ""


PROVIDERS: dict[str, Provider] = {
    p.id: p
    for p in (
        Provider("anthropic", "Anthropic", "https://platform.claude.com/settings/keys", "sk-ant-…", ("sk-ant-",)),
        Provider("openai", "OpenAI", "https://platform.openai.com/api-keys", "sk-…"),
        Provider(
            "google", "Google Gemini", "https://aistudio.google.com/apikey", "AIza…", ("AIza",),
            note="On Google's free tier, Google may use what you send to improve its products.",
        ),
        Provider("xai", "xAI Grok", "https://console.x.ai/team/default/api-keys", "xai-…", ("xai-",)),
        Provider("openrouter", "OpenRouter", "https://openrouter.ai/settings/keys", "sk-or-…", ("sk-or-",)),
    )
}
DEFAULT_PROVIDER = "anthropic"


def provider_of_key(key: str) -> str | None:
    """The provider a key clearly belongs to, or None when its shape doesn't say."""
    return next((p.id for p in PROVIDERS.values() if p.prefixes and key.startswith(p.prefixes)), None)


def connect(provider: str, api_key: str | None = None, timeout: float = TIMEOUT, retries: int = MAX_RETRIES) -> Adapter:
    """Without a key, the SDK reads the provider's usual environment variable."""
    match provider:
        case "anthropic":
            return AnthropicAdapter(api_key, timeout, retries)
        case "openai":
            return OpenAIAdapter(api_key, timeout, retries)
        case "google":
            return GoogleAdapter(api_key, timeout, retries)
        case "xai":
            return GrokAdapter(api_key, timeout, retries)
        case "openrouter":
            return OpenRouterAdapter(api_key, timeout, retries)
    raise ValueError(f"unknown AI provider: {provider}")


def _finished(req: Request, text: str) -> str:
    if not text.strip():
        raise ModelRefused(f"{req.model} returned nothing for the {req.name} request")
    return text


# --- Anthropic ----------------------------------------------------------------

# Models that support the server-side refusal fallback ("default" routing).
_FALLBACK_MODELS = {"claude-sonnet-5-5", "claude-opus-5-5"}


class AnthropicAdapter:
    label = PROVIDERS["anthropic"].label

    def __init__(self, api_key: str | None, timeout: float, retries: int):
        import anthropic

        self.sdk = anthropic
        self.client = anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=retries)

    def _error(self, e: Exception) -> ProviderError:
        if isinstance(e, self.sdk.APIStatusError):
            return ProviderError(self.label, _kind(e.status_code), e.status_code, e.message)
        return ProviderError(self.label, "unreachable")

    def verify(self) -> None:
        try:
            self.client.models.list(limit=1)
        except (self.sdk.APIStatusError, self.sdk.APIConnectionError) as e:
            raise self._error(e) from e

    def complete(self, req: Request) -> Reply:
        system: list[dict[str, Any]] = [{"type": "text", "text": s} for s in req.system]
        if req.cache_system:
            system[-1]["cache_control"] = {"type": "ephemeral"}
        content: list[dict[str, Any]] = [{"type": "text", "text": req.text}]
        if req.image_url:
            content.insert(0, {"type": "image", "source": {"type": "url", "url": req.image_url}})
        output_config: dict[str, Any] = {"effort": req.effort}
        if req.schema:
            output_config["format"] = {"type": "json_schema", "schema": req.schema}
        kwargs: dict[str, Any] = dict(
            model=req.model,
            max_tokens=req.max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config=output_config,
        )
        try:
            if req.model in _FALLBACK_MODELS:
                resp = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
                )
            else:
                resp = self.client.messages.create(**kwargs)
        except (self.sdk.APIStatusError, self.sdk.APIConnectionError) as e:
            raise self._error(e) from e
        if resp.stop_reason == "refusal":
            category = getattr(getattr(resp, "stop_details", None), "category", None)
            raise ModelRefused(f"{req.model} declined the {req.name} request: {category}")
        if resp.stop_reason == "max_tokens":
            raise OutputTruncated(f"{req.name} on {req.model} hit max_tokens; raise it in the config")
        u = resp.usage
        return Reply(
            text=_finished(req, "".join(b.text for b in resp.content if b.type == "text")),
            model=resp.model or req.model,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
        )


# --- OpenAI (Responses API) -----------------------------------------------------


class OpenAIAdapter:
    label = PROVIDERS["openai"].label
    base_url: str | None = None
    key_variable = "OPENAI_API_KEY"

    def __init__(self, api_key: str | None, timeout: float, retries: int):
        import openai

        # Read the variable here rather than in the SDK, which would send
        # OPENAI_API_KEY to the other services that share this adapter.
        api_key = api_key or os.environ.get(self.key_variable)
        if not api_key:
            raise ValueError(f"set {self.key_variable} to use {self.label}")
        self.sdk = openai
        self.client = openai.OpenAI(api_key=api_key, base_url=self.base_url, timeout=timeout, max_retries=retries)

    def _error(self, e: Exception) -> ProviderError:
        if isinstance(e, self.sdk.APIStatusError):
            return ProviderError(self.label, _kind(e.status_code), e.status_code, e.message)
        return ProviderError(self.label, "unreachable")

    def verify(self) -> None:
        try:
            self.client.models.list()
        except (self.sdk.APIStatusError, self.sdk.APIConnectionError) as e:
            raise self._error(e) from e

    def _system(self, text: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {"instructions": text, "input": messages}

    def _charged(self, usage: Any) -> float | None:
        return None  # OpenAI doesn't say

    def complete(self, req: Request) -> Reply:
        content: list[dict[str, Any]] = [{"type": "input_text", "text": req.text}]
        if req.image_url:
            content.insert(0, {"type": "input_image", "image_url": req.image_url, "detail": "auto"})
        kwargs: dict[str, Any] = {}
        if req.schema:
            kwargs["text"] = {
                "format": {"type": "json_schema", "name": req.name, "schema": req.schema, "strict": True}
            }
        try:
            resp = self.client.responses.create(
                model=req.model,
                **self._system("\n\n".join(req.system), [{"role": "user", "content": content}]),
                reasoning={"effort": req.effort},
                max_output_tokens=req.max_tokens,
                store=False,
                **kwargs,
            )
        except (self.sdk.APIStatusError, self.sdk.APIConnectionError) as e:
            raise self._error(e) from e
        if resp.status == "incomplete":
            reason = resp.incomplete_details.reason if resp.incomplete_details else None
            if reason == "max_output_tokens":
                raise OutputTruncated(f"{req.name} on {req.model} hit max_tokens; raise it in the config")
            raise ModelRefused(f"{req.model} stopped the {req.name} request: {reason}")
        if resp.status == "failed":
            raise ProviderError(self.label, "server", detail=resp.error.message if resp.error else "the request failed")
        for item in resp.output:
            if item.type == "message" and any(c.type == "refusal" for c in item.content):
                raise ModelRefused(f"{req.model} declined the {req.name} request")
        u = resp.usage
        details = u.input_tokens_details
        read, written = details.cached_tokens or 0, getattr(details, "cache_write_tokens", None) or 0
        return Reply(
            text=_finished(req, resp.output_text),
            model=resp.model or req.model,
            input_tokens=max(0, u.input_tokens - read - written),
            output_tokens=u.output_tokens,
            cache_read_tokens=read,
            cache_write_tokens=written,
            usd=self._charged(u),
        )


# --- xAI Grok (its own Responses API, reached with OpenAI's SDK as its docs do) ----


class GrokAdapter(OpenAIAdapter):
    label = PROVIDERS["xai"].label
    base_url = "https://api.grok.com/v1"
    key_variable = "XAI_API_KEY"

    def _error(self, e: Exception) -> ProviderError:
        if isinstance(e, self.sdk.APIStatusError) and "Incorrect API key" in str(e.body or e.message):
            return ProviderError(self.label, "auth", e.status_code)  # xAI answers 400, not 401
        return super()._error(e)

    def verify(self) -> None:
        try:
            info = self.client.get("/api-key", cast_to=object)
        except (self.sdk.APIStatusError, self.sdk.APIConnectionError) as e:
            raise self._error(e) from e
        if isinstance(info, dict) and (info.get("api_key_blocked") or info.get("api_key_disabled")):
            raise ProviderError(self.label, "auth")

    def _system(self, text: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {"input": [{"role": "system", "content": text}, *messages]}

    def _charged(self, usage: Any) -> float | None:
        ticks = getattr(usage, "cost_in_usd_ticks", None)
        return None if ticks is None else ticks / 10_000_000_000


# --- OpenRouter (Chat Completions) ------------------------------------------------


class OpenRouterAdapter(OpenAIAdapter):
    label = PROVIDERS["openrouter"].label
    base_url = "https://openrouter.ai/api/v1"
    key_variable = "OPENROUTER_API_KEY"

    def verify(self) -> None:
        # OpenRouter's model list is public, so ask about the key itself.
        try:
            self.client.get("/key", cast_to=object)
        except (self.sdk.APIStatusError, self.sdk.APIConnectionError) as e:
            raise self._error(e) from e

    def complete(self, req: Request) -> Reply:
        system: list[dict[str, Any]] = [{"type": "text", "text": s} for s in req.system]
        if req.cache_system and req.model.startswith("anthropic/"):
            system[-1]["cache_control"] = {"type": "ephemeral"}  # others cache on their own
        content: list[dict[str, Any]] = [{"type": "text", "text": req.text}]
        if req.image_url:
            content.append({"type": "image_url", "image_url": {"url": req.image_url}})
        extra: dict[str, Any] = {"reasoning": {"effort": req.effort}}
        kwargs: dict[str, Any] = {}
        if req.schema:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": req.name, "schema": req.schema, "strict": True},
            }
            extra["provider"] = {"require_parameters": True}  # only hosts that enforce the schema
        try:
            resp = self.client.chat.completions.create(
                model=req.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
                max_tokens=req.max_tokens,
                extra_body=extra,
                **kwargs,
            )
        except (self.sdk.APIStatusError, self.sdk.APIConnectionError) as e:
            raise self._error(e) from e
        if not resp.choices:  # an upstream failure can arrive as a 200 with an error body
            error = getattr(resp, "error", None) or {}
            code = error.get("code") if isinstance(error.get("code"), int) else None
            raise ProviderError(self.label, _kind(code), code, error.get("message", "the request failed"))
        choice = resp.choices[0]
        if choice.finish_reason == "length":
            raise OutputTruncated(f"{req.name} on {req.model} hit max_tokens; raise it in the config")
        if choice.finish_reason == "error":
            raise ProviderError(self.label, "server", detail="the model's host failed mid-answer")
        if choice.finish_reason == "content_filter" or choice.message.refusal:
            raise ModelRefused(f"{req.model} declined the {req.name} request")
        text = _finished(req, choice.message.content or "")
        u = resp.usage
        if u is None:
            return Reply(text=text, model=resp.model or req.model)
        details = u.prompt_tokens_details
        read = (details.cached_tokens or 0) if details else 0
        written = (details.cache_write_tokens or 0) if details else 0
        return Reply(
            text=text,
            model=resp.model or req.model,
            input_tokens=max(0, u.prompt_tokens - read - written),
            output_tokens=u.completion_tokens,
            cache_read_tokens=read,
            cache_write_tokens=written,
            usd=getattr(u, "cost", None),
        )


# --- Google Gemini (Interactions API) -----------------------------------------------


class GoogleAdapter:
    label = PROVIDERS["google"].label

    def __init__(self, api_key: str | None, timeout: float, retries: int):
        from google import genai
        from google.genai import _interactions, errors, types

        # The Interactions API has its own error classes, exported only from here.
        self.api_errors = (errors.APIError, _interactions.APIError)
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(timeout * 1000), retry_options=types.HttpRetryOptions(attempts=retries + 1)
            ),
        )

    def _error(self, e: Exception) -> ProviderError:
        import httpx
        import httpx2

        if isinstance(e, (httpx.TransportError, httpx2.TransportError)):
            return ProviderError(self.label, "unreachable")
        status = getattr(e, "status_code", None) or getattr(e, "code", None)
        if status is None:
            return ProviderError(self.label, "unreachable")
        text = str(e)
        if "API_KEY_INVALID" in text:  # Google answers 400, not 401, for a bad key
            return ProviderError(self.label, "auth", status)
        return ProviderError(self.label, _kind(status), status, text[:300])

    def _errors(self) -> tuple[type[Exception], ...]:
        import httpx
        import httpx2

        return (*self.api_errors, httpx.TransportError, httpx2.TransportError)

    def verify(self) -> None:
        try:
            self.client.models.list(config={"page_size": 1})
        except self._errors() as e:
            raise self._error(e) from e

    def complete(self, req: Request) -> Reply:
        content: list[dict[str, Any]] = [{"type": "text", "text": req.text}]
        if req.image_url:
            # Gemini takes image bytes, not links to arbitrary sites.
            ctype, data = get_public(req.image_url, accept="image/")
            content.insert(0, {
                "type": "image",
                "mime_type": ctype.split(";")[0].strip(),
                "data": base64.b64encode(data).decode(),
            })
        kwargs: dict[str, Any] = {}
        if req.schema:
            kwargs["response_format"] = {"type": "text", "mime_type": "application/json", "schema": req.schema}
        try:
            resp = self.client.interactions.create(
                model=req.model,
                system_instruction="\n\n".join(req.system),
                input=content,
                generation_config={"thinking_level": req.effort, "max_output_tokens": req.max_tokens},
                store=False,
                **kwargs,
            )
        except self._errors() as e:
            raise self._error(e) from e
        if resp.status == "incomplete":
            raise OutputTruncated(f"{req.name} on {req.model} hit max_tokens; raise it in the config")
        if resp.status != "completed":
            detail = "; ".join(x.message or x.code or "" for x in resp.errors or [])
            raise ProviderError(self.label, "server", detail=detail or f"the request ended as {resp.status}")
        text = _finished(req, resp.output_text or "")
        u = resp.usage
        if u is None:
            return Reply(text=text, model=req.model)
        read = u.total_cached_tokens or 0
        return Reply(
            text=text,
            model=req.model,
            input_tokens=max(0, (u.total_input_tokens or 0) - read),
            output_tokens=(u.total_output_tokens or 0) + (u.total_thought_tokens or 0),
            cache_read_tokens=read,
        )
