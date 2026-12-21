# FACTORY.md — how this factory was run

## Seats

| Seat | Harness | Model | Provider | Effort |
|---|---|---|---|---|
| Factory Coordinator | OpenCode | `qwen/qwen3-coder-30b-a3b-instruct` | OpenRouter | not set (model offers no effort levels; ran at its default) |
| Factory Implementer | OpenCode | `thinkingmachines/inkling-2-mini` | OpenRouter | high |
| Factory Reviewer | OpenCode | `openai/gpt-oss-120b` | OpenRouter | high |

Each seat has a mandate in `mandates/` naming its harness, model and effort. The mandates describe what a seat owns, how it hands off and when it rejects. They name no track endpoints or fields.

The coordinator's Band profile text still describes an earlier model (`openai/gpt-6.1-sol`). The seat actually ran `qwen3-coder`, which matches its mandate. The profile was not edited during the run, so the mismatch remains in Band.

## Design choices

- **Cheap models for the seats.** The implementer and reviewer models were chosen from a small correctness check on four objective functions. `inkling-2-mini` scored 24 of 25 at the lowest input price. The reviewer was first set to `gpt-6.1-sol` and then moved to `gpt-oss-120b`, which scored the same (21 of 25) at a fraction of the price. The check is small and only covers those four functions.
- **Sequential stages.** The dispatch asks the coordinator to build one stage at a time, starting from the previous stage's code, and to keep earlier stages unchanged.
- **Independent review.** The reviewer checks the implementer's output against the spec, not against the implementer's plan.
- **Gates.** A stage was accepted only when the room showed a reviewer ACCEPT. Repository commits were made by the seats, and the reviewer checked the committed revision.

## What worked

- Stage 1 was built by the band in the room and passes the shipped isolated gate.
- Stage 2 was built by the band in the same room, with a reviewer ACCEPT recorded on commit `a84a11e`.
- Seats handed work to each other by @-mention, and the reviewer rejected earlier Stage 1 work (missing Dockerfile and report) and the band repaired it.

## What failed

1. **Stage 1 first attempts.** The first Dockerfile copied files from the wrong paths and failed the build. The reviewer rejected it, and the repaired version passed.
2. **Stage 2 does not pass the shipped check.** The release-creation endpoint rejects the request body with a 422. The room accepted Stage 2 on the seats' own score, so the gap was missed in review. This is the largest gap in the submission.
3. **Reviewer and coordinator stalls.** The reviewer went silent after the Stage 2 work. Band showed it as green, but the session was parked and not bound to the room. Binding it to the room fixed the connection, but the seats stayed idle after that.
4. **Stage 3 stall.** Stage 3 was dispatched in a second room (`d6a8a5bc`), and the coordinator reported it complete. The code was never committed and no reviewer verdict was reached. Stage 3 is not in this repository.
5. **A dispatch with extra text.** The Stage 3 dispatch was pasted together with my pre-send notes, so those notes reached the room. This is visible in the room log.
6. **Quota errors.** Several seats hit provider `402` errors when several generated at once. Adding credits cleared them.
7. **Stale files.** Bench scripts and scratch folders from testing were removed or left out of the repository.

## Costs and time

- **Usage file:** `usage.json` is empty because all seats ran on OpenCode, which `harness usage` does not read.
- **Band usage:** Band's usage view covers this machine's coding agents, but its totals mix in practice rooms and unattributed sessions, so they do not isolate this run. No submitted-run cost is claimed here.
- **Time:** The submitted room `a8b5c498` ran from the first Stage 1 dispatch to the Stage 2 acceptance, with stalls in between. The Stage 3 room (`d6a8a5bc`) was open briefly before it stalled.

## How the factory catches a bad result

- The reviewer rejects work that does not match the spec and sends the fix back through the room.
- The harness shipped check runs against each stage folder. Its failure (Stage 2 above) is the main evidence that a result was not good enough.
- A stage is not claimed as complete until the shipped check passes.

## Not included

- `stage-2-*.md` notes, `verify*` folders and `evidence/` are scratch material and are not part of the submission.
- The earlier practice repositories (`result-factory`) and the rejected Stage 3 attempt (`old-stage-3-attempt`) are kept outside this repository.
