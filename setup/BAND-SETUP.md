# BAND factory configuration

Configured 16 December 2026 through Band Desktop's official `band` CLI, version 0.6.3.

| Role | BAND handle | Runtime | Model for future sessions | Effort | Provider |
|---|---|---|---|---|---|
| Coordinator | `ikwancode/factory-coordinator` | OpenCode | `qwen/qwen3-coder-30b-a3b-instruct` | high | OpenRouter |
| Implementer | `ikwancode/factory-implementer` | OpenCode | `deepseek/deepseek-v4.1-flash` | high | OpenRouter |
| Reviewer | `ikwancode/factory-reviewer` | OpenCode | `openai/gpt-6.1-sol` | high | OpenRouter |

Each is a distinct BAND identity. The copied owner instructions match the generic
files in `mandates/`. Optional BAND library skills are disabled for future starts.
Seats run the OpenCode harness pointed at OpenRouter models. The OpenRouter API key
is read from the `OPENROUTER_API_KEY` environment variable only; no credential is
stored in the repository or in Git history, because `harness check` scans every
committed file (including a room export) for credential shapes.

Routing is cost-first: the coordinator consults the in-band factory router
(`./scripts/factory.sh route`) and assigns routine work to the cheapest seat that
fits (the lightweight implementer), escalating to the heavier reviewer only on
evidence. Telemetry and scoring are recorded by the `factory/` tooling
(`./scripts/factory.sh telemetry`, `score`); because OpenCode session logs are not
read by `harness usage`, those numbers are reported in `FACTORY.md`.

The model ids and per-token prices above are the defaults in `factory/tiers.json`
and must be replaced with the exact ids and prices OpenRouter publishes for the
account before a paid run. Actual inference usage must still be measured and
recorded after the run.

The unscored room is named **Dark Factory — Toy Rehearsal**. All three agents and the
human owner are members. The coordinator sent readiness checks and both teammates
replied with verified workspace and Docker checks. Rehearsal implementation is
committed at `b50ce2d6ec7c4c13cc33c6b5fdc32d61899ca74e`. Independent verification
at `41338087c1f4cc5d461440f48d10213821d8e37f` received an ACCEPT verdict after
8/8 official stage-1 checks passed in isolated mode. Independent default-port,
override-port and offline-container checks also passed. This was supervised practice.

The human chose to keep individual approvals and finish rehearsal first. The
rehearsal uses workspace sandboxing with command approval prompts. Docker and
BAND daemon access require escalation. Individual read-only readiness commands were
approved during practice. An unattended scored run needs its effective command
policy agreed and verified before dispatch; changing a parked template alone does
not change an already-created room session.

No scored room has been dispatched. Before starting one: complete practice, finalize
permission policy, create a fresh result checkout and room, ensure no practice memory
is carried over, verify actual per-room model/effort settings, and supply one initial
task dispatch. Keep subsequent human intervention out of that run.
