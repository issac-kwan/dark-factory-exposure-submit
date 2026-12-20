#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python3 -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"'
if [ ! -d "$ROOT/starfield-buildathon-2026" ]; then
  git clone https://github.com/band-ai/starfield-buildathon-2026.git "$ROOT/starfield-buildathon-2026"
fi
python3 -m venv "$ROOT/starfield-buildathon-2026/.venv"
"$ROOT/starfield-buildathon-2026/.venv/bin/python" -m pip install -r "$ROOT/starfield-buildathon-2026/harness/requirements.txt"
PLAYWRIGHT_BROWSERS_PATH="$ROOT/.cache/ms-playwright" "$ROOT/starfield-buildathon-2026/.venv/bin/python" -m playwright install chromium
"$ROOT/scripts/harness.sh" --help
