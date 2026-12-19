#!/usr/bin/env bash
# Scan tracked + staged files for private terms listed in the local, gitignored .private-denylist.
# Usage: scripts/check/scan-private.sh [--all]   (--all also scans untracked, non-ignored files)
# Uses git grep, so file names with spaces or non-ASCII characters are scanned too, and a read error
# fails the scan instead of being mistaken for "no match".
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
LIST=.private-denylist
if [ ! -f "$LIST" ]; then
  echo "No $LIST found — create one (one regex per line) to enable the private-term scan." >&2
  exit 0
fi
PATTERNS=$(mktemp)
trap 'rm -f "$PATTERNS"' EXIT
grep -vE '^\s*(#|$)' "$LIST" > "$PATTERNS" || true
if [ ! -s "$PATTERNS" ]; then
  echo "$LIST has no patterns — nothing to scan for" >&2
  exit 0
fi
if [ "${1:-}" = "--all" ]; then
  N=$(git ls-files --cached --others --exclude-standard | wc -l | tr -d ' ')
  set +e
  git grep -nIiE --untracked -f "$PATTERNS"
  rc=$?
  set -e
else
  N=$(git ls-files --cached | wc -l | tr -d ' ')
  set +e
  git grep -nIiE -f "$PATTERNS"
  rc=$?
  set -e
fi
if [ "$rc" -eq 0 ]; then
  echo "✗ private terms found (see above)" >&2
  exit 1
elif [ "$rc" -ne 1 ]; then
  echo "✗ private-term scan failed (git grep exit $rc)" >&2
  exit 2
fi
echo "✓ no private terms found in $N files"
