#!/usr/bin/env bash
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
failed=0
check() { if "$@"; then echo "OK: $*"; else echo "ACTION NEEDED: $*"; failed=1; fi; }
check python3 -c 'import sys; assert sys.version_info >= (3,12); print(sys.version.split()[0])'
check git --version
check gh auth status
check docker info --format '{{.ServerVersion}}'
check "$ROOT/scripts/harness.sh" --help
PLAYWRIGHT_BROWSERS_PATH="$ROOT/.cache/ms-playwright" "$ROOT/starfield-buildathon-2026/.venv/bin/python" - <<'PY'
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content('<title>Harness prerequisite check</title>')
    assert page.title() == 'Harness prerequisite check'
    browser.close()
print('OK: Chromium launches')
PY
if [ "$?" -ne 0 ]; then failed=1; fi
exit "$failed"
