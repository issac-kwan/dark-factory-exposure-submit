#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PLAYWRIGHT_BROWSERS_PATH="$ROOT/.cache/ms-playwright"
cd "$ROOT/starfield-buildathon-2026"
exec .venv/bin/python -m harness "$@"
