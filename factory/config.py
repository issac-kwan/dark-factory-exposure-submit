"""Tier registry, task classification and factory configuration.

The tier registry is the cost/capability ladder the model router climbs. It is
data, not policy: edit ``factory/tiers.json`` (or the ``models`` section here as
a fallback) to plug in the exact model ids OpenRouter publishes for your account.
Model ids, per-token prices and capability weights should be taken from the
OpenRouter models list, not guessed.

Track-agnostic by design: this module never names a stage, endpoint or field, so
it can live in the same repository as the generic mandates without leaking track
vocabulary.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PACKAGE_DIR / "tiers.json"

# Fast default classifications so the router works before the registry is tuned.
# These are generic task shapes a coding-agent band performs; they carry no track
# vocabulary and are safe to keep in a generic mandate context.
TASK_CLASSES: dict[str, int] = {
    # (task_class, minimum capability weight)
    "locate_read": 3,          # grep/read, small edits, summarising existing code
    "scaffold": 4,             # boilerplate, config, tooling, formatting
    "verification": 4,         # running checks, reading logs, building evidence
    "editorial": 5,            # review commentary, mandate/README prose
    "implementation": 7,       # substantive code changes
    "design": 8,               # architecture, tricky correctness reasoning
    "transfer": 8,             # large-context handoff / state transfer reasoning
}


@dataclass
class Tier:
    id: str
    label: str
    model: str
    cost_in_per_1k: float
    cost_out_per_1k: float
    capability: float
    max_attempts: int = 2
    notes: str = ""

    @property
    def qualifier(self) -> str:
        return self.label


@dataclass
class TaskClass:
    name: str
    min_capability: float


@dataclass
class Config:
    tiers: list[Tier] = field(default_factory=list)
    task_classes: dict[str, float] = field(default_factory=dict)
    score_floor: float = 0.6           # below this, escalate the model
    escalate_after_failures: int = 1   # consecutive failures before move up a tier
    max_escalation: int = 2            # how many ladder steps above the default
    default_tier: str = "t0"
    budget_cap_usd: float = 50.0       # stop-gate per stage run
    context_window: int = 200_000

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Config":
        source = Path(path) if path else CONFIG_PATH
        if source.exists():
            data = json.loads(source.read_text())
        else:
            data = default_tiers()
        cfg = cls(
            tiers=[Tier(**t) for t in data.get("tiers", [])],
            task_classes=dict(data.get("task_classes", TASK_CLASSES)),
            score_floor=float(data.get("score_floor", 0.6)),
            escalate_after_failures=int(data.get("escalate_after_failures", 1)),
            max_escalation=int(data.get("max_escalation", 2)),
            default_tier=data.get("default_tier", "t0"),
            budget_cap_usd=float(data.get("budget_cap_usd", 50.0)),
            context_window=int(data.get("context_window", 200_000)),
        )
        if not cfg.tiers:
            cfg.tiers = [Tier(**t) for t in default_tiers()["tiers"]]
        return cfg

    # -- helpers -----------------------------------------------------------
    def tier(self, tier_id: str) -> Tier:
        for t in self.tiers:
            if t.id == tier_id:
                return t
        raise KeyError(f"unknown tier: {tier_id}")

    def ordered_tiers(self) -> list[Tier]:
        return sorted(self.tiers, key=lambda t: t.capability)

    def index_of(self, tier_id: str) -> int:
        for i, t in enumerate(self.ordered_tiers()):
            if t.id == tier_id:
                return i
        raise KeyError(tier_id)

    def cost_of(self, model: str, tokens_in: int, tokens_out: int) -> float:
        for t in self.tiers:
            if t.model == model:
                return (
                    t.cost_in_per_1k * tokens_in / 1000
                    + t.cost_out_per_1k * tokens_out / 1000
                )
        return 0.0

    def tier_for_model(self, model: str) -> Tier | None:
        for t in self.tiers:
            if t.model == model:
                return t
        return None

    def tier_for_task(self, task_class: str) -> Tier:
        need = self.task_classes.get(task_class, 4.0)
        for t in self.ordered_tiers():
            if t.capability >= need:
                return t
        return self.ordered_tiers()[-1]


def default_tiers() -> dict[str, Any]:
    # Placeholder defaults, to be replaced from the live OpenRouter catalog.
    # Prices are per 1k tokens (USD), capability is a 0-10 relative weight used
    # only for routing, not for correctness.
    return {
        "tiers": [
            {
                "id": "t0",
                "label": "lightweight",
                "model": "deepseek/deepseek-v4.1-flash",
                "cost_in_per_1k": 0.00005,
                "cost_out_per_1k": 0.00048,
                "capability": 4,
                "max_attempts": 2,
                "notes": "Cheap, fast, strong for routine code.",
            },
            {
                "id": "t1",
                "label": "mid",
                "model": "qwen/qwen3-coder-30b-a3b-instruct",
                "cost_in_per_1k": 0.00015,
                "cost_out_per_1k": 0.0006,
                "capability": 6,
                "max_attempts": 2,
                "notes": "Dedicated coder model; default for implementation and review.",
            },
            {
                "id": "t2",
                "label": "heavy",
                "model": "openai/gpt-6.1-sol",
                "cost_in_per_1k": 0.002,
                "cost_out_per_1k": 0.01,
                "capability": 9,
                "max_attempts": 3,
                "notes": "Escalation tier for hard correctness/design bugs.",
            },
        ],
        "task_classes": TASK_CLASSES,
        "score_floor": 0.6,
        "escalate_after_failures": 1,
        "max_escalation": 2,
        "default_tier": "t0",
        "budget_cap_usd": 50.0,
        "context_window": 200_000,
    }


def api_key_from_env() -> str | None:
    return os.environ.get("OPENROUTER_API_KEY")
