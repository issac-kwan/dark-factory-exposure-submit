#!/usr/bin/env bash
# Run technical acceptance on the host. Never fabricates independent review.
set -Eeuo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="${EXPOSURE_WORKSPACE:-$(cd "$REPO/../.." && pwd)}"
PYTHON="$ROOT/starfield-buildathon-2026/.venv/bin/python"
if [[ "${1:-}" == "--help" ]]; then
  echo 'Usage: ./scripts/accept-stage4.sh'
  echo 'Requires host Docker and permission to bind localhost. Runs local, HTTP,'
  echo 'cumulative isolated Stage 4 and all-stage checks; preserves unique logs.'
  echo 'Does not commit, push, freeze, or replace independent review.'
  exit 0
fi
if [[ $# -ne 0 ]]; then echo 'Unexpected arguments; use --help.' >&2; exit 2; fi
mkdir -p "$ROOT/band-work/checks"
OUT="$(mktemp -d "$ROOT/band-work/checks/stage4-acceptance-XXXXXXXX")"
STEP='preflight'
trap 'status=$?; if [[ $status -ne 0 ]]; then printf "BLOCKED OR FAILED: %s (exit %s)\nEvidence: %s\n" "$STEP" "$status" "$OUT" >&2; printf "%s\n" "$STEP" > "$OUT/incomplete-step.txt"; fi' EXIT
printf 'Evidence: %s\n' "$OUT"
docker info --format '{{.ServerVersion}}' > "$OUT/docker-version.log" 2>&1
"$PYTHON" - <<'PY' > "$OUT/listener-preflight.log" 2>&1
import socket
with socket.socket() as listener:
    listener.bind(('127.0.0.1', 0))
print('Local HTTP binding available.')
PY
STEP='frozen predecessor validation'
for stage in stage-1 stage-2 stage-3; do
  git -C "$REPO" diff --exit-code HEAD -- "$stage"
done
"$PYTHON" - "$REPO" <<'PY' > "$OUT/source-manifest.json"
import hashlib,json,pathlib,subprocess,sys
repo=pathlib.Path(sys.argv[1])
files=[path for path in (repo/'stage-4').rglob('*') if path.is_file()
       and not any(part in ('__pycache__','data','.git') for part in path.parts)
       and not path.name.endswith(('.pyc','.sqlite3','.sqlite3-wal','.sqlite3-shm'))]
print(json.dumps({'revision':subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip(),
    'provenance':'working-tree', 'files':{str(path.relative_to(repo)):hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(files)}},indent=2))
PY
STEP='local application tests'
"$PYTHON" "$REPO/stage-4/check_local.py" > "$OUT/local-tests.log" 2>&1
STEP='real HTTP concurrency and crash tests'
(cd "$REPO/stage-4" && "$PYTHON" -m unittest test_http -v) > "$OUT/http-tests.log" 2>&1
STEP='cumulative isolated Stage 4 harness'
"$ROOT/scripts/harness.sh" run --track exposure --repo "$REPO" --stage 4 --mode isolated --out "$OUT/official-stage4" > "$OUT/official-stage4-console.log" 2>&1
STEP='Stage 4 report validation'
"$PYTHON" - "$OUT/official-stage4/report.json" <<'PY'
import json,sys
report=json.load(open(sys.argv[1]))
assert report.get('mode')=='isolated' and report.get('state')=='completed', report
assert report.get('highest_contiguous')==4, report
assert all(report.get('stages',{}).get(str(stage))=='pass' for stage in range(1,5)), report
for stage in range(1,5):
    counts=report['checks'][str(stage)]
    assert counts['collected']>0 and counts['passed']==counts['collected'], counts
    assert all(counts.get(key,0)==0 for key in ('failed','errors','skipped','deselected','xfailed','leaks','fabrications')), counts
print('Cumulative isolated Stage 4 suites passed without skipped cases.')
PY
STEP='all-stage isolated harness'
"$ROOT/scripts/harness.sh" run --track exposure --repo "$REPO" --all --mode isolated --out "$OUT/official-all" > "$OUT/official-all-console.log" 2>&1
STEP='all-stage report validation'
"$PYTHON" - "$OUT/official-all" <<'PYREPORT'
import json,pathlib,sys
root=pathlib.Path(sys.argv[1])
for stage in range(1,5):
    report=json.loads((root/f'stage-{stage}'/'report.json').read_text())
    assert report.get('mode')=='isolated' and report.get('state')=='completed', report
    assert report.get('highest_contiguous',0)>=stage, report
    for previous in range(1,stage+1):
        assert report.get('stages',{}).get(str(previous))=='pass', report
        counts=report['checks'][str(previous)]
        assert counts['collected']>0 and counts['passed']==counts['collected'], counts
        assert all(counts.get(key,0)==0 for key in ('failed','errors','skipped','deselected','xfailed','leaks','fabrications')), counts
print('Every stage folder passed its cumulative isolated suites without skips.')
PYREPORT
printf '%s\n' 'Technical checks finished. Independent exact-revision review and release gates remain required.' | tee "$OUT/technical-checks-finished.txt"
printf 'Evidence: %s\n' "$OUT"
