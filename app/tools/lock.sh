#!/usr/bin/env bash
# Writes the lock files the images and CI install from (requirements/*.txt, with hashes), resolved for Linux and
# Python 3.12 as in the Dockerfile. Without arguments, versions already in a lock file are kept and only what
# pyproject.toml added or removed changes. --upgrade moves every package to the newest version pyproject.toml
# allows. --check exits 1 if the lock files don't match pyproject.toml (CI runs this).
#
#   bash tools/lock.sh             # after changing dependencies in pyproject.toml (needs Docker, or Python 3.12)
#   bash tools/lock.sh --upgrade   # refresh every pin, then run the tests
set -euo pipefail
cd "$(dirname "$0")/.."
mode="${1:-}"
PIP_TOOLS="pip-tools==7.7.0"

compile() {   # compile <output> <extras...>
  local out=$1; shift
  local extras=()
  for e in "$@"; do extras+=(--extra "$e"); done
  local upgrade=()
  [ "$mode" = "--upgrade" ] && upgrade=(--upgrade)
  python -m piptools compile --quiet --generate-hashes --allow-unsafe --strip-extras --no-emit-index-url \
    --resolver=backtracking "${upgrade[@]}" "${extras[@]}" --output-file "$out" pyproject.toml
}

run() {
  compile requirements/image.txt nlp telegram   # the base image (Dockerfile)
  compile requirements/test.txt test            # CI's tests
}

if [ "${TEALEAVES_LOCK_INSIDE:-}" != 1 ] && ! python3 -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
  # Not Python 3.12 here: resolve inside the Dockerfile's base image instead.
  exec docker run --rm -v "$PWD:/src" -w /src -e TEALEAVES_LOCK_INSIDE=1 -e HOME=/tmp \
    --user "$(id -u):$(id -g)" python:3.12-slim \
    bash -c "pip install --quiet --user '$PIP_TOOLS' && PATH=/tmp/.local/bin:\$PATH bash tools/lock.sh $mode"
fi
python3 -m pip install --quiet "$PIP_TOOLS" 2>/dev/null || python3 -m pip install --quiet --user "$PIP_TOOLS"

if [ "$mode" = "--check" ]; then
  before=$(cat requirements/image.txt requirements/test.txt)
  mode="" run
  after=$(cat requirements/image.txt requirements/test.txt)
  if [ "$before" != "$after" ]; then
    git --no-pager diff -- requirements/ || true
    echo "The lock files don't match pyproject.toml: run bash tools/lock.sh and commit requirements/." >&2
    exit 1
  fi
  echo "Lock files match pyproject.toml."
else
  run
fi
