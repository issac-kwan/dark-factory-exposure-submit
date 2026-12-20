"""Rubric scoring for agent outputs.

The scorer turns a set of graded criteria into a single 0-1 score. The score is
the signal that drives the closed loop: a score below the floor triggers model
escalation or prompt refinement, and a high score lets the band accept without
burning another model tier.

The rubric is generic (criteria reference the quality of any work item, not the
challenge), so it is safe alongside the generic mandates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Generic criteria, each with a weight and an optional "gate" flag meaning the
# work item cannot pass regardless of the other criteria if that criterion fails.
CRITERIA: dict[str, dict[str, Any]] = {
    "correctness": {"weight": 0.4, "gate": True},
    "spec_coverage": {"weight": 0.25, "gate": True},
    "maintainability": {"weight": 0.15, "gate": False},
    "evidence_quality": {"weight": 0.1, "gate": False},
    "honesty": {"weight": 0.1, "gate": True},
}


@dataclass
class RubricScore:
    scores: dict[str, float] = field(default_factory=dict)
    weighted: float = 0.0
    gated_failed: bool = False
    verdict: str = "ESCAPE"


def score(scores: dict[str, float]) -> RubricScore:
    """score a dict of criterion -> 0..1 float."""
    total_weight = 0.0
    acc = 0.0
    gated_failed = False
    for name, spec in CRITERIA.items():
        value = float(scores.get(name, 0.0))
        value = max(0.0, min(1.0, value))
        weight = spec["weight"]
        acc += value * weight
        total_weight += weight
        if spec.get("gate") and value < 0.5:
            gated_failed = True
    weighted = acc / total_weight if total_weight else 0.0
    if gated_failed:
        verdict = "REJECT"
    elif weighted >= 0.85:
        verdict = "ACCEPT"
    elif weighted >= 0.7:
        verdict = "ACCEPT_WITH_NOTES"
    elif weighted >= 0.5:
        verdict = "RETRY"
    else:
        verdict = "ESCAPE"
    return RubricScore(scores=scores, weighted=round(weighted, 4),
                       gated_failed=gated_failed, verdict=verdict)


def should_escalate(result: RubricScore, floor: float) -> bool:
    return result.gated_failed or result.weighted < floor
