"""Structured telemetry: JSONL trace, aggregators and a summary report.

The trace is a line-delimited JSON file that records one event per model call and
one per verification gate. It is the machine-readable counterpart of the
"factory run log" described in FACTORY.md. Because OpenRouter calls made through
a non-Claude/Codex harness are not captured by ``harness usage``, this trace is
the band's own source of truth for model spend, latency and failure modes.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory.client import CallEnvelope


@dataclass
class TraceStore:
    path: Path
    _items: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def open(cls, path: str | Path) -> "TraceStore":
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return cls(path=p)

    def record(self, envelope: CallEnvelope | dict[str, Any]) -> None:
        item = envelope.as_dict() if isinstance(envelope, CallEnvelope) else dict(envelope)
        self._items.append(item)

    def flush(self) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            for item in self._items:
                fh.write(json.dumps(item, sort_keys=True) + "\n")
        self._items.clear()

    def load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def aggregate(self, events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        events = events if events is not None else self.load()
        by_model: dict[str, dict[str, Any]] = {}
        by_tier: dict[str, dict[str, Any]] = {}
        failures: Counter[str] = Counter()
        total_cost = 0.0
        total_in = 0
        total_out = 0
        latencies: list[float] = []

        for ev in events:
            cost = ev.get("cost_usd", 0.0)
            total_cost += cost
            total_in += ev.get("tokens_in", 0)
            total_out += ev.get("tokens_out", 0)
            model = ev.get("model", "unknown")
            tier = ev.get("tier", "unknown")
            ok = ev.get("status") == "ok"
            if ev.get("latency_ms") is not None:
                latencies.append(ev["latency_ms"])

            m = by_model.setdefault(
                model, {"calls": 0, "cost_usd": 0.0, "failures": 0}
            )
            m["calls"] += 1
            m["cost_usd"] += cost
            m["failures"] += 0 if ok else 1

            t = by_tier.setdefault(tier, {"calls": 0, "cost_usd": 0.0, "failures": 0})
            t["calls"] += 1
            t["cost_usd"] += cost
            t["failures"] += 0 if ok else 1

            if not ok:
                failures[ev.get("failure_mode") or ev.get("status") or "unknown"] += 1

        for bucket in (by_model, by_tier):
            for a in bucket.values():
                a["cost_usd"] = round(a["cost_usd"], 6)

        return {
            "events": len(events),
            "total_cost_usd": round(total_cost, 6),
            "total_tokens_in": total_in,
            "total_tokens_out": total_out,
            "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
            "by_model": by_model,
            "by_tier": by_tier,
            "failure_modes": dict(failures),
        }

    def summary(self, events: list[dict[str, Any]] | None = None) -> str:
        agg = self.aggregate(events)
        lines = [
            f"events          {agg['events']}",
            f"total cost      ${agg['total_cost_usd']:.6f}",
            f"tokens in/out   {agg['total_tokens_in']} / {agg['total_tokens_out']}",
            f"avg latency     {agg['avg_latency_ms']} ms",
            f"failure modes   {agg['failure_modes']}",
        ]
        if agg["by_model"]:
            lines.append("by model:")
            for model, a in agg["by_model"].items():
                lines.append(
                    f"  {model:<40} calls={a['calls']:<4} cost=${a['cost_usd']:.6f} "
                    f"failures={a['failures']}"
                )
        if agg["by_tier"]:
            lines.append("by tier:")
            for tier, a in agg["by_tier"].items():
                lines.append(
                    f"  {tier:<10} calls={a['calls']:<4} cost=${a['cost_usd']:.6f} "
                    f"failures={a['failures']}"
                )
        return "\n".join(lines)
