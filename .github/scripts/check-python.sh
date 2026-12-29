#!/usr/bin/env bash
# A fresh process, home and temporary files for each interpreter on this runner.
set -euo pipefail
expected=${1:?expected Python major.minor}
actual=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
if [[ "$actual" != "$expected" ]]; then
  echo "::error::Expected Python $expected, found $actual"
  exit 1
fi
sandbox=$(mktemp -d "${RUNNER_TEMP:?}/taskflow-$expected.XXXXXXXX")
trap 'rm -rf -- "$sandbox"' EXIT
export HOME="$sandbox/home" TMPDIR="$sandbox/tmp" PYTHONNOUSERSITE=1
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file
mkdir "$HOME" "$TMPDIR"
python3 --version
git --version
status=0
python3 -B -m unittest discover -s scripts -v 2>&1 | tee "$sandbox/tests.log" || {
  status=1
  awk '/^(ERROR|FAIL): [a-zA-Z0-9_]+ / {print "::error::" $1 " " $2}' "$sandbox/tests.log"
}
python3 -B scripts/check_invariants.py || status=1
exit "$status"
