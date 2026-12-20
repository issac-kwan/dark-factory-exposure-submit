# Setup status — 16 December 2026

Public result repository: https://github.com/issac-kwan/dark-factory-exposure

Verified: Python 3.12.3, Git 2.55.0, authenticated GitHub CLI, Docker Engine
29.6.1 responding, official pinned harness dependencies installed, harness CLI
working, and downloaded Chromium launching and rendering a local page. Docker
successfully pulled and ran the official hello-world container. The installed Codex
CLI reports that it is logged in using ChatGPT; its use from BAND is unverified.

The official kickoff repository is in `starfield-buildathon-2026/`, with its own
`.venv/`. Browser binaries are in `.cache/ms-playwright/`. Use
`scripts/harness.sh` so the harness receives the browser path automatically.

`band-work/result/` is the separately initialized public result repository.
It contains administrative preparation documents only. `band-work/toy-result/`
is a separate practice repository initialized from the official toy scaffold.
`band-work/checks/` is reserved for non-overwriting harness output directories.

`scripts/doctor.sh` passed with network and local Docker access. Running it inside
a restricted agent sandbox can report authentication or socket failures despite
working host credentials. Grant the appropriate tool access rather than replacing
working credentials based on those sandbox errors.

The offline submission check currently reports exactly three expected problems:
missing stage-1, missing configured mandates, and missing authentic room export.
No service correctness or eligibility success has been claimed.

Band Desktop is installed and was launched. Its UI could not be inspected reliably
by the available automation, so BAND login, workspace access and seat configuration
are unverified. A mounted Band installer was also visible alongside the installed
application. Open `/Applications/Band.app` directly.

## Next actions

1. Register/sign in for the hackathon and confirm the submission channel.
2. Sign in to BAND. Test its access to the existing authenticated Codex runtime
   or authenticate another chosen runtime, and select a budget or usage limit.
3. Configure distinct Coordinator, Implementer and Reviewer seats, using the local
   `setup/mandates/*.template` files after replacing their header values with the
   actual harness/model/effort. Exact live handles must match routing and filenames.
4. Run the toy practice loop first, including independent checks and room export.
5. Finalize the factory before starting a fresh scored room and clean result
   checkout. Local `setup/dispatch.txt` provides the paths and sequence; do not paste
   it into a live room until configuration and practice are complete.

## Useful commands

From the workspace root:

```sh
./scripts/doctor.sh
./scripts/harness.sh --help
./scripts/harness.sh run --track toy --repo "$PWD/band-work/toy-result" --stage 1
./scripts/harness.sh check "$PWD/band-work/result" --track exposure
```

The toy scaffold is not a completed solution: a failing toy run before agents build
it is expected. For actual stage acceptance, use the official isolated-mode checks
and the full specification audit.
