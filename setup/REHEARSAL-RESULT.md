# Toy rehearsal result — 16 December 2026

The supervised BAND toy stage-1 build/review loop passed with individual approvals
kept enabled. No scored Exposure work has started.

- Factory Implementer source commit: `b50ce2d6ec7c4c13cc33c6b5fdc32d61899ca74e`.
- Factory Reviewer verification commit and independently accepted revision:
  `41338087c1f4cc5d461440f48d10213821d8e37f`.
- Official isolated stage-1 harness: 8 collected, 8 passed, no failures/errors/skips.
  Claimed stage 1. The automatic next-stage probe failed as expected.
- Independent checks: documented startup, default/override ports, resource limits,
  offline operation, resets and concurrent shared increments passed.
- Coordinator final report: accepted and stopped. All three room tasks are done.
- Actual model usage was extracted from the three seat sessions as `gpt-6.1-sol`;
  the supervising setup chat and automatic approval-review sessions were excluded.

Room: [Dark Factory — Toy Rehearsal](https://app.band.ai/rooms/b461fac1-bc67-47f2-8086-4add8a5989c2/tasks).
Practice source and evidence metadata are prepared on the separate local
`codex/toy-rehearsal` branch, preserving the BAND agents' original commits. Publication
requires explicit approval: automatic review rejected publishing the evidence payload
to a public branch without that authorization. No practice implementation is merged
into the Exposure submission branch.

## Packaging still pending

The console's **Download full room transcript** action was selected. The browser
did not return an accessible saved-file path. macOS denied Downloads-folder access,
and browser security policy blocked opening its downloads-management page.

Move that downloaded full JSON, unchanged, into the local practice checkout as:

`/Users/kwanchingnam/Documents/ChatGPT/Dark Factory Hackathon/band-work/toy-result/room.json`

Then run the official offline check and inspect for private values before publishing
the export. A constructed message-page JSON is not a substitute for the full export.
Service verification has passed; room-log eligibility has not yet been validated.

Practice findings strengthened generic mandates: reconcile delayed replies before
declaring blockers, and include complete requirement text in every handoff. Failed
self-check and independent-runner attempts were preserved. The factory is still
configured to require individual command approvals.
