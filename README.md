> Current status: Stage 1 is implemented and passes the official isolated harness (8/8) and supplementary checks. See [Stage 1 result](STAGE-1-RESULT.md). Authentic room export is still missing; this was supervised development. Earlier preparation status below is historical.

# Dark Factory — Exposure

Entrant: issac-kwan. Track: Exposure. Event: Starfield x BAND Dark Factory Hackathon.

Status: preparation only. No scored factory run or completed service stage is claimed.

This is the result repository, separate from the official challenge package and local
practice material. The service will be produced by at least three distinct coding-agent
seats collaborating in Band Desktop. Each completed stage will be a standalone folder
with its own source, Dockerfile and RUN.md; earlier stages will remain frozen.

Read FACTORY.md for the proposed workflow and current setup status. Once the factory
has actually run, this repository must also contain final mandates matching live seat
identities and models, authentic room exports, measured usage, and completed stages.
No placeholders are supplied for those evidence artifacts.

## Preparation tools

The `setup/` directory contains the delivery plan, setup status, a dispatch draft,
and unconfigured generic mandate templates. `scripts/` contains environment setup,
prerequisite checks and the harness wrapper. These are preparation tools; no service
implementation has been produced yet.

On a new checkout with Python 3.12+, Git, GitHub CLI and Docker installed:

```sh
bash scripts/bootstrap.sh
bash scripts/doctor.sh
```

Sign in to GitHub and BAND and start Docker before running the prerequisite check.
The bootstrap downloads the current official challenge package without opening
individual stage specifications. Check the package revision against the latest
organizer release before the scored run. The dispatch and setup notes record the
original machine's paths; update those absolute paths for another checkout.

Official rules and setup:
https://github.com/band-ai/starfield-buildathon-2026/blob/main/docs/participant-guide.md

The final submission also requires a presentation and a video showing the factory
working. This repository is not yet a valid hackathon entry.
