# Factory tooling (model router, telemetry, scoring, gates, benchmark)

This package is the **in-band**, compliance-safe implementation of the OpenRouter
layers that guide the band. It is factory tooling only: it never replaces Band
Desktop, never writes staged service code, and never sits inside a `stage-N/`
folder. The graded entry is still a Band Desktop room collaboration (≥3 distinct
seats, generic mandates, a room export). This tooling tells the orchestration
which model tier to try next and records what actually happened.

## Why in-band?

The official guide gates the entry on the work being produced in a Band Desktop
room by ≥3 distinct seats and traced in `room.json`; code you write yourself does
not count. So the OpenRouter intelligence is expressed two ways that both comply:

1. **Generic mandates** in `mandates/` that describe *how* the seats route,
   escalate, feed failures back, score and verify — never naming the track.
2. **This tooling**, invoked by the band, which provides the model tier ladder,
   the telemetry trace, the rubric scorer, the verification gates and the
   benchmark. It reads `OPENROUTER_API_KEY` from the environment only.

Non-Claude/Codex harnesses (OpenCode, etc.) are not captured by `harness usage`,
so this trace is the band's own source of truth for model spend, latency and
failure modes; the numbers are reported in `FACTORY.md`.

## Setup

```sh
export OPENROUTER_API_KEY=<your-openrouter-key>   # never commit this
./scripts/factory.sh --help
```

`factory/tiers.json` is populated with three live, coding-capable models (light /
mid / heavy) with real per-token prices from OpenRouter's catalog. Re-check them
with `./scripts/factory.sh benchmark --trace runs/bench.jsonl` before a paid run:
model ids and prices change, and the client falls back to a stubbed envelope in
dry-run mode without a key.

## Commands

```sh
# Recommend the cheapest model tier that fits a task (cost-first, escalating on
# that task_id's recorded failures).
./scripts/factory.sh route --task-id hard-bug "fix the concurrency invariant"

# One low-cost live call to confirm connectivity (stub if no key).
./scripts/factory.sh smoke --dry-run "hello"

# Aggregate a JSONL trace: total cost, tokens, latency, failure modes, by model.
./scripts/factory.sh telemetry --trace runs/trace.jsonl

# Grade an output against the rubric; below the floor => escalate.
./scripts/factory.sh score --correctness 0.6 --spec-coverage 0.9 --honesty 1

# Sweep every tier over sample tasks, pairing cost with a correctness evaluator.
./scripts/factory.sh benchmark --dry-run

# Real objective correctness via a shell check per task.
./scripts/factory.sh benchmark \
  --problem-set factory/problem-sets/checks.json \
  --evaluator command --command "python3 verify.py {output}"

# Real correctness for a coding factory: apply the model's diff to a scratch copy
# of the repo and run the stage suite; correctness = fraction that passes.
./scripts/factory.sh benchmark \
  --problem-set factory/problem-sets/exposure-sample.json \
  --evaluator patch --repo "$PWD" --stage 4 \
  --suite-cmd "python3 -m unittest discover -s . -p 'test_*.py'"

# Run the official harness gate and validate there are no skipped/blocked cases.
./scripts/factory.sh verify \
  --repo /abs/repo --stage 4 \
  --harness-python "/abs/starfield-buildathon-2026/.venv/bin/python" \
  --harness-args "-m harness" \
  --harness-cwd "/abs/starfield-buildathon-2026" \
  --out /abs/band-work/checks/factory-s4
```

## Architecture

| Layer | Module | What it does |
| --- | --- | --- |
| Core | `client.py` | OpenRouter client, per-call `CallEnvelope` (tokens, cost, latency, status, failure mode), reads key from env |
| Router | `router.py` | Cost-first tier selection + dynamic escalation per task, based on telemetry failures |
| Telemetry | `telemetry.py` | JSONL trace, aggregators (cost/model/tier, latency, failure-mode histogram) |
| Scoring | `scoring.py` | 0–1 rubric; below the floor triggers escalation or prompt refinement |
| Gates | `verify.py` | Runs the official harness, rejects skipped/deselected/partial suites, checks frozen predecessors |
| Correctness | `correctness.py` | Objective evaluators: `CommandEvaluator` (shell check) and `StagePatchEvaluator` (apply the model's diff to a scratch repo and run the stage suite) |
| Benchmark | `benchmark.py` | Model-tier sweep measuring API cost vs solution correctness |

## Closed loop

A verification gate failure or a low rubric score is appended to the next
attempt's context and increments that `task_id`'s failure count, which moves the
router one rung up for the retry. Success resets the count. The same trace feeds
the telemetry summary and the benchmark, so routing decisions are always made on
measured cost/correctness, never guessed.
