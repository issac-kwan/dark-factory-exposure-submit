"""Command-line entry point for the factory tooling.

Examples
--------
    python -m factory route "verify the new check passes in isolated mode"
    python -m factory smoke "say hello"
    python -m factory telemetry --trace runs/trace.jsonl
    python -m factory score --correctness 0.9 --spec-coverage 0.8 --honesty 1
    python -m factory benchmark --dry-run
    python -m factory verify --stage 4 --harness /path/to/harness.sh --repo /path

All commands run offline (dry-run) unless ``OPENROUTER_API_KEY`` is present and
``--dry-run`` is not passed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from factory.benchmark import run_benchmark
from factory.client import OpenRouterClient
from factory.config import Config
from factory.router import TaskRouter
from factory.scoring import CRITERIA, score, should_escalate
from factory.telemetry import TraceStore
from factory.verify import gate_from_report, validate_report


def _config(args: argparse.Namespace) -> Config:
    return Config.load(getattr(args, "config", None))


def _client(config: Config, args: argparse.Namespace, telemetry: TraceStore | None) -> OpenRouterClient:
    return OpenRouterClient(
        config=config,
        dry_run=getattr(args, "dry_run", False),
        telemetry=telemetry,
    )


def cmd_route(args: argparse.Namespace) -> int:
    config = _config(args)
    router = TaskRouter(config)
    desc = " ".join(args.description) or ""
    decision = router.recommend_tier(args.task_id or "task", desc)
    print(f"task_id       {decision.task_id}")
    print(f"task_class    {decision.task_class}")
    print(f"base tier     {decision.base_tier_id} ({decision.base_model})")
    print(f"recommended   {decision.tier_id} ({decision.model})")
    print(f"escalation    +{decision.escalated_steps} rungs")
    print(f"reason        {decision.reason}")
    return 0


def cmd_smoke(args: argparse.Namespace) -> int:
    config = _config(args)
    telemetry = TraceStore.open(args.trace)
    client = _client(config, args, telemetry)
    env = client.complete(
        model=config.tier("t0").model,
        messages=[{"role": "user", "content": " ".join(args.prompt) or "say hello"}],
        task_id="smoke",
        seat_role="smoke",
        tier="t0",
    )
    telemetry.flush()
    print(json.dumps(env.as_dict(), indent=2, sort_keys=True))
    print("dry_run:", client.dry_run)
    return 0


def cmd_telemetry(args: argparse.Namespace) -> int:
    store = TraceStore.open(args.trace)
    events = store.load()
    if not events:
        print(f"trace empty: {args.trace} (no events recorded)")
        return 0
    print(store.summary(events))
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    config = _config(args)
    scores = {
        "correctness": args.correctness,
        "spec_coverage": args.spec_coverage,
        "maintainability": args.maintainability,
        "evidence_quality": args.evidence_quality,
        "honesty": args.honesty,
    }
    result = score(scores)
    print(f"weighted      {result.weighted}")
    print(f"verdict       {result.verdict}")
    print(f"gated_failed  {result.gated_failed}")
    print(f"floor         {config.score_floor}")
    print(f"escalate      {should_escalate(result, config.score_floor)}")
    return 0


def cmd_benchmark(args: argparse.Namespace) -> int:
    config = _config(args)
    telemetry = TraceStore.open(args.trace)
    client = _client(config, args, telemetry)

    tasks = _load_tasks(args)
    evaluator = _build_evaluator(args)
    report = run_benchmark(config, tasks, evaluator, client, telemetry)
    telemetry.flush()
    print(f"evaluator: {getattr(args, 'evaluator', 'stub')} | outputs: {report.output_dir}")
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(report.to_markdown())
    return 0


def _load_tasks(args: argparse.Namespace) -> list[dict[str, Any]]:
    if getattr(args, "problem_set", None):
        data = json.loads(Path(args.problem_set).read_text())
        return data.get("tasks", data if isinstance(data, list) else [])
    return [
        {
            "task_id": "locate",
            "prompt": "Locate where the service binds its listener and report the line.",
            "messages": [{"role": "user", "content": "Locate where the service binds its listener."}],
        },
        {
            "task_id": "implement",
            "prompt": "Implement a small endpoint that accepts an integer and returns it plus one.",
            "messages": [{"role": "user", "content": "Implement a small function."}],
        },
        {
            "task_id": "design",
            "prompt": "Design the correct handling of overlapping time intervals without double counting.",
            "messages": [{"role": "user", "content": "Design interval semantics."}],
        },
    ]


def _build_evaluator(args: argparse.Namespace):
    kind = getattr(args, "evaluator", "stub")
    if getattr(args, "suite_cmd", None) and kind == "stub":
        kind = "patch"
    if kind == "stub":
        return lambda output, task: 0.85 if task.get("task_id") == "locate" else 0.7
    if kind == "command":
        from factory.correctness import CommandEvaluator

        return CommandEvaluator(getattr(args, "command", "") or "test -s {output}")
    if kind == "patch":
        from factory.correctness import StagePatchEvaluator

        if not getattr(args, "repo", None) or not getattr(args, "stage", None):
            raise SystemExit("evaluator=patch needs --repo and --stage")
        return StagePatchEvaluator(
            source_dir=args.repo,
            stage=args.stage,
            suite_cmd=_split_suite_cmd(getattr(args, "suite_cmd", None)),
        )


def _split_suite_cmd(cmd: str | None) -> list[str] | None:
    if not cmd:
        return None
    import shlex

    return shlex.split(cmd)
    raise SystemExit(f"unknown evaluator: {kind}")


def cmd_verify(args: argparse.Namespace) -> int:
    if not args.harness_python:
        print(
            "verify needs --harness-python (full path to the venv python) and "
            "--harness-args (e.g. \"-m harness\") to run the official gate.",
            file=sys.stderr,
        )
        return 2
    from factory.verify import run_harness

    harness_cmd = [args.harness_python, *(_split_suite_cmd(args.harness_args) or ["-m", "harness"])]
    result = run_harness(
        repo=args.repo,
        stage=args.stage,
        all_stages=args.all,
        mode=args.mode,
        harness_cmd=harness_cmd,
        harness_cwd=args.harness_cwd,
        out_dir=args.out,
    )
    print(result.describe())
    if result.stdout.strip():
        print("--- harness stdout (tail) ---")
        print("\n".join(result.stdout.strip().splitlines()[-12:]))
    if not result.ok:
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="factory", description="Factory tooling for an OpenRouter band.")
    parser.add_argument("--config", help="path to tier config JSON (default: factory/tiers.json)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("route", help="recommend a model tier for a task")
    p.add_argument("--task-id", default="task")
    p.add_argument("description", nargs="*", help="task description words")
    p.set_defaults(fn=cmd_route)

    p = sub.add_parser("smoke", help="make one zero/low-cost call to check connectivity")
    p.add_argument("--trace", default="runs/trace.jsonl")
    p.add_argument("--dry-run", action="store_true", help="force offline stub response")
    p.add_argument("prompt", nargs="*", default=[])
    p.set_defaults(fn=cmd_smoke)

    p = sub.add_parser("telemetry", help="aggregate a JSONL trace")
    p.add_argument("--trace", default="runs/trace.jsonl")
    p.set_defaults(fn=cmd_telemetry)

    p = sub.add_parser("score", help="grade an output against the rubric")
    for name in CRITERIA:
        p.add_argument(f"--{name.replace('_', '-')}", dest=name, type=float, default=0.5)
    p.set_defaults(fn=cmd_score)

    p = sub.add_parser("benchmark", help="sweep tiers and report cost vs correctness")
    p.add_argument("--trace", default="runs/trace.jsonl")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="force offline stub responses")
    p.add_argument("--problem-set", help="JSON file with {tasks:[...]} to sweep")
    p.add_argument(
        "--evaluator", choices=["stub", "command", "patch"], default="stub",
        help="stub=fixed score; command=run a shell check; patch=apply diff and run the suite",
    )
    p.add_argument("--command", help="command template for evaluator=command ({output} = response file)")
    p.add_argument("--repo", help="repo root for evaluator=patch (source of stage-N)")
    p.add_argument("--stage", type=int, help="stage number for evaluator=patch")
    p.add_argument(
        "--suite-cmd",
        help="suite command for evaluator=patch, e.g. 'python3 -m unittest discover' (implies --evaluator patch)",
    )
    p.set_defaults(fn=cmd_benchmark)

    p = sub.add_parser("verify", help="run the official harness gate")
    p.add_argument("--repo", required=True)
    p.add_argument("--stage", type=int, required=True)
    p.add_argument("--harness-python", help="full path to the venv python (handles spaces)")
    p.add_argument("--harness-args", default="-m harness", help="args after the interpreter, e.g. \"-m harness\"")
    p.add_argument("--harness-cwd", help="working dir for the harness (kickoff root so the module resolves)")
    p.add_argument("--out", help="new directory for the harness report (validated for no skips)")
    p.add_argument("--mode", default="isolated")
    p.add_argument("--all", action="store_true")
    p.set_defaults(fn=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
