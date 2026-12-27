#!/usr/bin/env bash
# Writes the lock files the images and CI install from (requirements/*.txt, every package pinned with its hashes),
# resolved for Linux and Python 3.12 as in the Dockerfile (#33). Without arguments, versions already in a lock file
# are kept and only what pyproject.toml added or removed changes. --upgrade moves every package to the newest
# version pyproject.toml allows. --check exits 1 if the pinned versions no longer match pyproject.toml (CI runs it);
# it compares versions only, since a package can add wheels, and so hashes, to a version it already published.
# The spaCy models' lock (models.txt) is made by tools/lock_models.py, for the spaCy in image.txt (#351).
# The GPU image's two locks (torch.txt and gpu.txt) are made by tools/lock_gpu.py, from requirements/torch.in and the
# gpu extra; --check asks no index for those, and --upgrade leaves torch.txt alone.
#
#   bash tools/lock.sh             # after changing dependencies in pyproject.toml (uses Docker without Python 3.12)
#   bash tools/lock.sh --upgrade   # refresh every pin, then run the tests
#   bash tools/lock.sh --check
set -euo pipefail
cd "$(dirname "$0")/.."
mode="${1:-}"
case "$mode" in "" | --upgrade | --check) ;; *) echo "usage: bash tools/lock.sh [--upgrade | --check]" >&2; exit 2 ;; esac
PIP_TOOLS="pip-tools==7.7.0"
PIP="pip==26.3.1"   # the base image's is older, and lock_gpu.py needs this one or later (OLDEST_PIP)
LOCKS=(requirements/image.txt requirements/test.txt requirements/audit.txt requirements/docs.txt)

compile() {   # compile <output> <extras...>, from pyproject.toml; or compile <output> --from <file.in>
  local out=$1; shift
  local src=pyproject.toml
  if [ "${1:-}" = "--from" ]; then src=$2; shift 2; fi
  local args=(--quiet --generate-hashes --allow-unsafe --strip-extras --no-emit-index-url --resolver=backtracking)
  [ "$mode" = "--upgrade" ] && args+=(--upgrade)
  for e in "$@"; do args+=(--extra "$e"); done
  python3 -m piptools compile "${args[@]}" --output-file "$out" "$src"
}

run() {
  compile requirements/image.txt nlp telegram   # the images (Dockerfile): the dependencies and two extras
  compile requirements/test.txt test            # CI's tests
  compile requirements/audit.txt --from requirements/audit.in   # the security workflow's pip-audit (#159)
  compile requirements/docs.txt --from requirements/docs.in     # the docs website (#380)
}

pins() {   # name==version lines of the lock files, without hashes or comments
  grep -hE '^[A-Za-z0-9._-]+==' "${LOCKS[@]}" | sed 's/ .*//' | sort
}

if [ "${TEALEAVES_LOCK_INSIDE:-}" != 1 ] && ! python3 -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
  # Not Python 3.12 here: resolve inside the Dockerfile's base image instead.
  exec docker run --rm --platform linux/amd64 -v "$PWD:/src" -w /src -e TEALEAVES_LOCK_INSIDE=1 -e HOME=/tmp \
    --user "$(id -u):$(id -g)" python:3.12-slim \
    bash -c "pip install --quiet --user '$PIP' '$PIP_TOOLS' && PATH=/tmp/.local/bin:\$PATH bash tools/lock.sh $mode"
fi
python3 -c 'import piptools' 2>/dev/null \
  || python3 -m pip install --quiet "$PIP_TOOLS" 2>/dev/null || python3 -m pip install --quiet --user "$PIP_TOOLS"

if [ "$mode" = "--check" ]; then
  before=$(pins)
  saved=$(mktemp -d)
  cp "${LOCKS[@]}" "$saved/"
  mode="" run
  after=$(pins)
  for f in "${LOCKS[@]}"; do cp "$saved/$(basename "$f")" "$f"; done   # leave the files as they were
  rm -rf "$saved"
  if [ "$before" != "$after" ]; then
    diff <(echo "$before") <(echo "$after") || true
    echo "The lock files don't match pyproject.toml: run bash tools/lock.sh in app/ and commit requirements/." >&2
    exit 1
  fi
  python3 tools/lock_models.py --check && python3 tools/lock_gpu.py --check \
    || { echo "Run bash tools/lock.sh in app/ and commit requirements/." >&2; exit 1; }
  echo "Lock files match pyproject.toml."
else
  run
  python3 tools/lock_models.py $mode
  python3 tools/lock_gpu.py $mode
fi
