"""Benchmark API cost against solution correctness across model tiers.

The benchmark answers the question the whole factory is built on: *does the
lightweight-first routing strategy actually save money without costing
correctness?* It sweeps every configured tier over a set of sample tasks, calls
the provider (or a dry-run stub), and pairs each result's measured cost with a
correctness score produced by an ``evaluator``.

The evaluator is injected so this module stays track-agnostic. In an Exposure
factory the evaluator would score the output by running the relevant harness
suite (or a held/objective metric) against the produced change; here it is just a
callable ``(output_text, task) -> 0..1 float``.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from factory.config import Config
from factory.telemetry import TraceStore

# An evaluator either implements ``evaluate(output_path, task) -> float`` (the
# factory.correctness protocol) or is a plain ``Callable[[str, dict], float]``.
Evaluator = Any


@dataclass
class BenchRow:
    tier_id: str
    model: str
    task_id: str
    cost_usd: float
    correctness: float
    latency_ms: float
    status: str


@dataclass
class BenchReport:
    rows: list[BenchRow] = field(default_factory=list)
    by_tier: dict[str, dict[str, Any]] = field(default_factory=dict)
    recommendation: str = ""
    output_dir: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rows": [vars(r) for r in self.rows],
            "by_tier": self.by_tier,
            "recommendation": self.recommendation,
        }

    def to_markdown(self) -> str:
        lines = ["| tier | model | task | cost | correctness | latency | status |",
                 "| --- | --- | --- | --- | --- | --- | --- |"]
        for r in self.rows:
            lines.append(
                f"| {r.tier_id} | {r.model} | {r.task_id} | ${r.cost_usd:.6f} | "
                f"{r.correctness:.3f} | {r.latency_ms:.1f}ms | {r.status} |"
            )
        lines.append("")
        lines.append("### Aggregated by tier")
        for tier, agg in self.by_tier.items():
            lines.append(
                f"- **{tier}**: calls={agg['calls']}, cost=${agg['cost_usd']:.6f}, "
                f"avg correctness={agg['avg_correctness']:.3f}"
            )
        lines.append("")
        lines.append(f"**Recommendation:** {self.recommendation}")
        return "\n".join(lines)


def run_benchmark(
    config: Config,
    tasks: list[dict[str, Any]],
    evaluator: Evaluator,
    client,
    telemetry: TraceStore,
    *,
    tiers: list[str] | None = None,
    output_dir: str | Path | None = None,
) -> BenchReport:
    """Sweep the given tiers (default: all) over ``tasks`` calling ``client``.

    Each response is written to ``output_dir/<task_id>-<tier>.txt`` (a temp dir if
    none given) so objective evaluators can judge the file on disk. ``evaluator``
    either implements ``evaluate(output_path, task)`` or is a 2-arg callable
    taking ``(output_text, task)``.
    """
    selected = [config.tier(t_id) for t_id in tiers] if tiers else config.ordered_tiers()
    report = BenchReport()
    out_root = Path(output_dir) if output_dir else Path(tempfile.mkdtemp(prefix="factory-bench-"))

    for tier in selected:
        for task in tasks:
            task_id = task.get("task_id", "task")
            messages = task.get("messages", [{"role": "user", "content": task.get("prompt", "")}])
            env = client.complete(
                model=tier.model,
                messages=messages,
                task_id=task_id,
                tier=tier.id,
                seat_role="benchmark",
                stage=task.get("stage", ""),
            )
            correctness = 0.0
            if env.status == "ok" and evaluator is not None:
                output_text = env.meta.get("output", "")
                out_path = out_root / f"{task_id}-{tier.id}.txt"
                out_path.write_text(output_text)
                if hasattr(evaluator, "evaluate"):
                    correctness = evaluator.evaluate(out_path, task)
                else:
                    correctness = evaluator(output_text, task)
                env.score = correctness
            env.meta["evaluator_correctness"] = correctness
            report.rows.append(
                BenchRow(
                    tier_id=tier.id, model=tier.model, task_id=task_id,
                    cost_usd=env.cost_usd, correctness=correctness,
                    latency_ms=env.latency_ms, status=env.status,
                )
            )
            report.output_dir = str(out_root)

    report.by_tier = _aggregate(report.rows)
    report.recommendation = _recommend(report.by_tier)
    return report


def _aggregate(rows: list[BenchRow]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        a = out.setdefault(r.tier_id, {"calls": 0, "cost_usd": 0.0, "correctness_sum": 0.0})
        a["calls"] += 1
        a["cost_usd"] += r.cost_usd
        a["correctness_sum"] += r.correctness
    for a in out.values():
        a["cost_usd"] = round(a["cost_usd"], 6)
        a["avg_correctness"] = round(a["correctness_sum"] / a["calls"], 4) if a["calls"] else 0.0
        a.pop("correctness_sum", None)
    return out


def _recommend(by_tier: dict[str, dict[str, Any]]) -> str:
    if not by_tier:
        return "No data; run with a set of tiers and tasks."
    # Find the cheapest tier whose correctness is within a small tolerance of the
    # best tier's correctness.
    best_correctness = max(a["avg_correctness"] for a in by_tier.values())
    cheapest = None
    for tier, a in by_tier.items():
        if a["avg_correctness"] >= best_correctness - 0.05:
            if cheapest is None or a["cost_usd"] < by_tier[cheapest]["cost_usd"]:
                cheapest = tier
    if cheapest:
        return (
            f"Use tier {cheapest} as the default: it reaches {by_tier[cheapest]['avg_correctness']:.3f}"
            f" correctness at ${by_tier[cheapest]['cost_usd']:.6f} total, within tolerance of the best."
        )
    return "No single tier dominates; consider a two-tier default + escalation policy."
