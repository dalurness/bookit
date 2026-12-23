"""Model routing, calls and cost accounting.

Each pipeline stage names itself; the config maps the stage to a model tier
(light or strong), an effort level and a token limit, and each AI provider to
the model it uses for each tier. Every call is recorded in the ledger with its
token counts and dollar cost, and the ledger enforces the per-article budget.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field, asdict
from importlib import resources
from pathlib import Path
from typing import Any, Callable

import httpx

from . import providers
from .providers import DEFAULT_PROVIDER

TIERS = ("light", "strong")


class BudgetExceeded(Exception):
    pass


def load_config(path: Path | None = None) -> dict[str, Any]:
    default = tomllib.loads(resources.files("bookit").joinpath("default_config.toml").read_text())
    if path is None:
        return default
    config = tomllib.loads(path.read_text())
    # A custom config can leave these out, or list only what it changes.
    for table in ("providers", "prices"):
        config[table] = {**default[table], **config.get(table, {})}
    return config


def resolve_model(config: dict[str, Any], provider: str, name: str) -> str:
    """Turn a tier into the provider's model. Any other name is already a model."""
    return config["providers"][provider][name] if name in TIERS else name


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
    by: str = ""  # the run that made the call


@dataclass
class Ledger:
    budget_usd: float
    path: Path | None = None  # saved here after every call, so a stopped run still accounts for its spending
    run_id: str = ""
    calls: list[Call] = field(default_factory=list)

    @property
    def spent(self) -> float:
        return sum(c.usd for c in self.calls)

    def spent_by(self, run_id: str) -> float:
        return sum(c.usd for c in self.calls if c.by == run_id)

    def record(self, call: Call) -> None:
        call.by = self.run_id
        self.calls.append(call)
        if self.path:
            self.save(self.path)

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
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(self.summary(), indent=2))
        tmp.replace(path)


class Router:
    def __init__(
        self, config: dict[str, Any], ledger: Ledger, provider: str = DEFAULT_PROVIDER, api_key: str | None = None,
        before_call: Callable[[], None] = lambda: None,
    ):
        if provider not in config["providers"]:
            raise ValueError(f"no models configured for AI provider {provider!r}")
        self.config = config
        self.ledger = ledger
        self.provider = provider
        self.api_key = api_key  # None: the SDK reads the provider's environment variable
        self.before_call = before_call
        self._adapter: providers.Adapter | None = None

    @property
    def adapter(self) -> providers.Adapter:
        if self._adapter is None:
            self._adapter = providers.connect(self.provider, self.api_key)
        return self._adapter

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
        system: list[str] | str,
        text: str,
        image_url: str | None = None,
        schema: dict[str, Any] | None = None,
        model: str | None = None,
        note: str = "",
    ) -> tuple[str, str]:
        """Run one call for a stage. Returns (text, model). With a schema, text is JSON.

        A system prompt given as a list is one that later calls repeat, so it is cached.
        """
        self.before_call()
        self.ledger.check()
        cfg = self.stage(stage)
        model = resolve_model(self.config, self.provider, model or cfg["model"])
        req = providers.Request(
            name=stage,
            model=model,
            system=[system] if isinstance(system, str) else system,
            text=text,
            image_url=image_url,
            schema=schema,
            effort=cfg.get("effort", "low"),
            max_tokens=cfg.get("max_tokens", 16000),
            cache_system=not isinstance(system, str),
        )
        reply = self._ollama(req) if model.startswith("ollama/") else self.adapter.complete(req)
        call = Call(
            stage=stage,
            model=reply.model,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cache_read_tokens=reply.cache_read_tokens,
            cache_write_tokens=reply.cache_write_tokens,
            note=note,
        )
        call.usd = self._cost(model, call) if reply.usd is None else reply.usd
        self.ledger.record(call)
        return reply.text, model

    def _ollama(self, req: providers.Request) -> providers.Reply:
        body: dict[str, Any] = {
            "model": req.model.removeprefix("ollama/"),
            "messages": [
                {"role": "system", "content": "\n\n".join(req.system)},
                {"role": "user", "content": req.text},
            ],
            "stream": False,
            "think": False,
        }
        if req.schema:
            body["format"] = req.schema
        url = self.config.get("ollama", {}).get("url", "http://localhost:11434")
        r = httpx.post(f"{url}/api/chat", json=body, timeout=600)
        r.raise_for_status()
        data = r.json()
        return providers.Reply(
            text=data["message"]["content"],
            model=req.model,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
        )
