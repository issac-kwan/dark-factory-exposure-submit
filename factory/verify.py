"""Verification gates that run the official harness and validate its report.

A gate is the band's acceptance boundary between stages. It shells out to the
official harness, then independently validates the resulting report so that a
stage is never accepted on the strength of a skipped, deselected or partially
executed suite. A gate that fails feeds back into the router (escalation) and
into the next attempt's context (closed loop).
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory.config import Config


@dataclass
class GateResult:
    stage: int
    ok: bool
    report: dict[str, Any] | None = None
    stdout: str = ""
    stderr: str = ""
    problems: list[str] = field(default_factory=list)

    def describe(self) -> str:
        lines = [f"stage {self.stage}: {'PASS' if self.ok else 'FAIL'}"]
        if not self.ok:
            lines.append("  problems:")
            lines += [f"    - {p}" for p in self.problems]
        return "\n".join(lines)


def run_harness(
    *,
    repo: str | Path,
    stage: int | None = None,
    all_stages: bool = False,
    mode: str = "isolated",
    harness_cmd: list[str] | None = None,
    harness_cwd: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> GateResult:
    """Run ``harness run`` and return a validated :class:`GateResult`.

    ``harness_cmd`` is the full harness invocation, e.g.
    ``["/path/starfield-buildathon-2026/.venv/bin/python", "-m", "harness"]``.
    It must be given explicitly; this module never guesses where the official
    package or venv lives. ``harness_cwd`` should be the kickoff root so the
    ``harness`` module resolves, and ``out_dir`` is the directory the harness
    writes its report into (validated to reject skipped/partial suites).
    """
    if not harness_cmd:
        raise ValueError("harness_cmd is required; pass the harness invocation")
    cmd = [*harness_cmd, "run", "--track", "exposure", "--repo", str(repo), "--mode", mode]
    if all_stages:
        cmd.append("--all")
    else:
        cmd += ["--stage", str(stage)]
    if out_dir:
        cmd += ["--out", str(out_dir)]
    proc = subprocess.run(cmd, text=True, capture_output=True, cwd=harness_cwd or None)
    result = GateResult(stage=stage or 0, ok=False, stdout=proc.stdout, stderr=proc.stderr)
    if proc.returncode != 0:
        result.problems.append(f"harness exited {proc.returncode}")
    if out_dir:
        report_path = Path(out_dir) / "report.json"
        if report_path.exists():
            result.report = json.loads(report_path.read_text())
            result.problems += validate_report(result.report, stage or result.report.get("highest_contiguous", 0))
        else:
            result.problems.append(f"no report.json at {report_path}")
    result.ok = not result.problems
    return result


def validate_report(report: dict[str, Any], stage: int) -> list[str]:
    """Return a list of problems; empty means the report is a clean pass."""
    problems: list[str] = []
    mode_ok = report.get("mode") in ("isolated",)
    if not mode_ok:
        problems.append(f"mode is {report.get('mode')!r}, expected 'isolated'")
    if report.get("state") != "completed":
        problems.append(f"state is {report.get('state')!r}, expected 'completed'")
    claimed = report.get("highest_contiguous")
    if stage and claimed is not None and claimed < stage:
        problems.append(f"highest_contiguous {claimed} < stage {stage}")
    # Every suite up to this stage must have collected and passed all cases.
    for s in range(1, stage + 1):
        counts = report.get("checks", {}).get(str(s))
        if counts is None:
            problems.append(f"no counts for suite {s}")
            continue
        if counts.get("collected", 0) <= 0:
            problems.append(f"suite {s} collected no cases")
        if counts.get("passed", 0) != counts.get("collected", 0):
            problems.append(
                f"suite {s}: passed {counts.get('passed')} of {counts.get('collected')}"
            )
        for key in (
            "failed", "errors", "skipped", "deselected", "xfailed", "leaks",
            "fabrications",
        ):
            if counts.get(key, 0) not in (0, None):
                problems.append(f"suite {s}: {key}={counts.get(key)}")
    return problems


def gate_from_report(stage: int, report: dict[str, Any]) -> GateResult:
    result = GateResult(stage=stage, ok=False, report=report)
    result.problems = validate_report(report, stage)
    result.ok = not result.problems
    return result


def assert_frozen_unchanged(repo: str | Path, stages: list[str]) -> list[str]:
    """Check frozen earlier folders are unmodified relative to HEAD."""
    problems: list[str] = []
    for stage in stages:
        proc = subprocess.run(
            ["git", "-C", str(repo), "diff", "--exit-code", "HEAD", "--", stage],
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0:
            problems.append(f"{stage} differs from HEAD (not frozen)")
    return problems


def require_config(config: Config) -> None:
    if config.budget_cap_usd <= 0:
        raise ValueError("budget_cap_usd must be positive")
