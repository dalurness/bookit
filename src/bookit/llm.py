"""Model routing, calls and cost accounting.

Each pipeline stage names itself; the config maps the stage to a model, an
effort level and a token limit. Every call is recorded in the ledger with its
token counts and dollar cost, and the ledger enforces the per-article budget.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field, asdict
from importlib import resources
from pathlib import Path
from typing import Any

import anthropic
import httpx

# Models that support the server-side refusal fallback ("default" routing).
_FALLBACK_MODELS = {"claude-sonnet-5-5", "claude-opus-5-5"}


class BudgetExceeded(Exception):
    pass


class ModelRefused(Exception):
    pass


def load_config(path: Path | None = None) -> dict[str, Any]:
    text = (
        path.read_text()
        if path
        else resources.files("bookit").joinpath("default_config.toml").read_text()
    )
    return tomllib.loads(text)


@dataclass
class Call:
    stage: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    usd: float = 0.0
    note: str = ""


@dataclass
class Ledger:
    budget_usd: float
    calls: list[Call] = field(default_factory=list)

    @property
    def spent(self) -> float:
        return sum(c.usd for c in self.calls)

    def check(self) -> None:
        if self.spent >= self.budget_usd:
            raise BudgetExceeded(f"spent ${self.spent:.4f}, budget is ${self.budget_usd:.2f}")

    def summary(self) -> dict[str, Any]:
        by_stage: dict[str, dict[str, Any]] = {}
        for c in self.calls:
            s = by_stage.setdefault(c.stage, {"calls": 0, "usd": 0.0, "input_tokens": 0, "output_tokens": 0})
            s["calls"] += 1
            s["usd"] = round(s["usd"] + c.usd, 6)
            s["input_tokens"] += c.input_tokens + c.cache_read_tokens + c.cache_write_tokens
            s["output_tokens"] += c.output_tokens
        return {"total_usd": round(self.spent, 6), "by_stage": by_stage, "calls": [asdict(c) for c in self.calls]}

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.summary(), indent=2))


class Router:
    def __init__(self, config: dict[str, Any], ledger: Ledger, api_key: str | None = None):
        self.config = config
        self.ledger = ledger
        self.api_key = api_key  # None: the SDK reads the environment or an `ant auth login` profile
        self._claude: anthropic.Anthropic | None = None

    @property
    def claude(self) -> anthropic.Anthropic:
        if self._claude is None:
            self._claude = anthropic.Anthropic(api_key=self.api_key) if self.api_key else anthropic.Anthropic()
        return self._claude

    def stage(self, name: str) -> dict[str, Any]:
        return self.config["stages"][name]

    def _cost(self, model: str, call: Call) -> float:
        p = self.config.get("prices", {}).get(model)
        if not p:
            return 0.0  # local models
        return (
            call.input_tokens * p["input"]
            + call.output_tokens * p["output"]
            + call.cache_read_tokens * p.get("cache_read", p["input"])
            + call.cache_write_tokens * p.get("cache_write", p["input"])
        ) / 1_000_000

    def complete(
        self,
        stage: str,
        system: list[dict[str, Any]] | str,
        content: list[dict[str, Any]] | str,
        schema: dict[str, Any] | None = None,
        model: str | None = None,
        note: str = "",
    ) -> tuple[str, str]:
        """Run one call for a stage. Returns (text, model). With a schema, text is JSON."""
        self.ledger.check()
        cfg = self.stage(stage)
        model = model or cfg["model"]
        if model.startswith("ollama/"):
            text, call = self._ollama(stage, model, system, content, schema)
        else:
            text, call = self._anthropic(stage, model, cfg, system, content, schema)
        call.note = note
        call.usd = self._cost(model, call)
        self.ledger.calls.append(call)
        return text, model

    def _anthropic(self, stage, model, cfg, system, content, schema) -> tuple[str, Call]:
        output_config: dict[str, Any] = {"effort": cfg.get("effort", "low")}
        if schema:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        kwargs: dict[str, Any] = dict(
            model=model,
            max_tokens=cfg.get("max_tokens", 16000),
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config=output_config,
        )
        if model in _FALLBACK_MODELS:
            resp = self.claude.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )
        else:
            resp = self.claude.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            raise ModelRefused(f"{model} declined the {stage} request: {getattr(details, 'category', None)}")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError(f"{stage} on {model} hit max_tokens; raise it in the config")
        text = "".join(b.text for b in resp.content if b.type == "text")
        u = resp.usage
        call = Call(
            stage=stage,
            model=resp.model or model,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
        )
        return text, call

    def _ollama(self, stage, model, system, content, schema) -> tuple[str, Call]:
        def flat(x: list[dict[str, Any]] | str) -> str:
            if isinstance(x, str):
                return x
            return "\n\n".join(b["text"] for b in x if b.get("type") == "text")

        body: dict[str, Any] = {
            "model": model.removeprefix("ollama/"),
            "messages": [
                {"role": "system", "content": flat(system)},
                {"role": "user", "content": flat(content)},
            ],
            "stream": False,
            "think": False,
        }
        if schema:
            body["format"] = schema
        url = self.config.get("ollama", {}).get("url", "http://localhost:11434")
        r = httpx.post(f"{url}/api/chat", json=body, timeout=600)
        r.raise_for_status()
        data = r.json()
        call = Call(
            stage=stage,
            model=model,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
        )
        return data["message"]["content"], call
