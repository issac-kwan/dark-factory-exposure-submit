"""In-band factory tooling for an OpenRouter-backed band.

This package implements the model-router, telemetry, scoring, verification-gate
and benchmarking layers that guide a Band Desktop factory whose seats run a
supported harness (e.g. OpenCode) pointed at OpenRouter models.

It is factory tooling only: it never replaces Band Desktop, never writes staged
service code, and never appears inside a stage-N folder. The graded submission is
still a Band Desktop room collaboration; this tooling tells the orchestration
which model tier to try next and records what actually happened.

Design goals
------------
- Cost-first routing: start on the cheapest tier that fits a task, escalate only
  on evidence.
- Structured telemetry: one envelope per model call (tokens, cost, latency,
  status, failure mode) in a JSONL trace, plus aggregators.
- Closed loop: verification failures and low scores feed back into the next
  attempt's context and can trigger model escalation or prompt refinement.
- Verification gates: run the official harness between stages and refuse to
  treat a run with skipped/blocked cases as a pass.
- Benchmarking: measure API cost and correctness across model tiers to validate
  the lightweight-first strategy.

Every module works without a live key in ``dry_run`` mode so the routing and
accounting logic is testable offline.
"""

__all__ = ["config", "client", "telemetry", "router", "scoring", "verify", "benchmark"]

from factory.config import Config, Tier, TaskClass  # noqa: E402
