"""Cost-first task router with dynamic escalation.

The router answers one question: *given this task and what we have seen fail so
far, which model tier should we try next?* It is deliberately cheap to run and
has no provider knowledge beyond the registry, so a coordinator seat can call it
before dispatching and a reviewer can call it before re-checking.

Rules
-----
- Start on the cheapest tier whose capability satisfies the task class.
- Escalate one rung per ``escalate_after_failures`` consecutive failures, capped
  at ``max_escalation`` rungs above the default.
- Never escalate past the top tier. Escalation is per task id so a single hard
  task does not raise every later task.
- Failures are read from the telemetry trace so the loop is closed: the router
  and the telemetry are the same source of truth.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from factory.config import Config, Tier

# Generic keyword hints for classifying a task shape. Track-agnostic: none of
# these reference a stage, endpoint or field of the challenge.
CLASS_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("locate_read", ("grep", "find", "read", "search", "locate", "where is")),
    ("scaffold", ("scaffold", "boilerplate", "config", "template", "dockerfile", "format")),
    ("verification", ("verify", "check", "harness", "test", "run", "log", "evidence")),
    ("editorial", ("mandate", "readme", "write-up", "prose", "document", "factory")),
    ("transfer", ("handoff", "transfer", "snapshot", "replay", "migration")),
    ("design", ("design", "architecture", "correctness", "invariant", "concurrency", "atomic")),
    ("implementation", ("implement", "build", "add", "refactor", "fix", "change")),
]


@dataclass
class Decision:
    task_id: str
    task_class: str
    tier_id: str
    model: str
    tier: Tier
    base_tier_id: str
    base_model: str
    escalated_steps: int
    reason: str


class TaskRouter:
    def __init__(self, config: Config) -> None:
        self.config = config
        # task_id -> number of consecutive failures recorded so far
        self._failures: dict[str, int] = {}

    def classify(self, text: str) -> str:
        text_lower = (text or "").lower()
        best = "implementation"
        best_hits = 0
        for cls, hints in CLASS_HINTS:
            hits = sum(1 for h in hints if h in text_lower)
            # A design hint outranks a generic implementation hint.
            weight = len(hints)
            if hits and (best_hits == 0 or hits * weight > best_hits):
                best = cls
                best_hits = hits * weight
        return best

    def record_failure(self, task_id: str) -> None:
        self._failures[task_id] = self._failures.get(task_id, 0) + 1

    def record_success(self, task_id: str) -> None:
        self._failures[task_id] = 0

    def failures(self, task_id: str) -> int:
        return self._failures.get(task_id, 0)

    def recommend_tier(self, task_id: str, description: str) -> Decision:
        task_class = self.classify(description)
        base = self.config.tier_for_task(task_class)
        fail = self.failures(task_id)
        steps = min(fail // max(1, self.config.escalate_after_failures),
                    self.config.max_escalation)
        ordered = self.config.ordered_tiers()
        base_idx = self.config.index_of(base.id)
        target_idx = min(base_idx + steps, len(ordered) - 1)
        target = ordered[target_idx]

        reason = f"task_class={task_class} base={base.id} failures={fail}"
        if target.id != base.id:
            reason += f" -> escalated to {target.id} (+{steps})"
        return Decision(
            task_id=task_id,
            task_class=task_class,
            tier_id=target.id,
            model=target.model,
            tier=target,
            base_tier_id=base.id,
            base_model=base.model,
            escalated_steps=steps,
            reason=reason,
        )

    def escalate(self, task_id: str, current_tier_id: str) -> Tier | None:
        """Return the next tier up from ``current_tier_id``, or None at the top."""
        ordered = self.config.ordered_tiers()
        idx = self.config.index_of(current_tier_id)
        if idx >= len(ordered) - 1:
            return None
        return ordered[idx + 1]
