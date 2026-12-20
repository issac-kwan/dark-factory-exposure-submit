#!/usr/bin/env bash
# Wrapper for the in-band factory tooling (model router, telemetry, scoring,
# verification gates, benchmarking) that guides an OpenRouter-backed band.
# Requires OPENROUTER_API_KEY to be set for live calls; without it the tools run
# in dry-run (offline stub) mode so routing/accounting can be exercised.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
exec python3 -m factory "$@"
