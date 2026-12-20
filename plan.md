# Dark Factory delivery plan

Plan for the submitted factory run. This is a clean-room, sequential build of
four independent, buildable Exposure HTTP services in `stage-1/` through
`stage-4/`, each with its own source, Dockerfile and RUN.md.

The band works from the supplied stage specifications, one stage at a time:
stage N is built from its own spec starting from stage N-1's code, and a stage
folder becomes immutable once the next stage's spec is opened. A verification
gate runs between stages and the reviewer returns an independent ACCEPT/REJECT
against the full requirements before a stage is accepted.

The factory tooling (model routing, telemetry, scoring, verification gates) is in
`factory/` and `scripts/`. See `FACTORY.md` for seat ownership, design choices,
failures handled, and measured costs.
