#!/bin/sh
# Local command: run the github-actions guard over this repo before pushing
# workflow changes. Install as .git/hooks/pre-push (or invoke from a task
# runner). Exit 2 on a missing runtime; never silently pass.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo=${1:-.}
if command -v python3 >/dev/null 2>&1; then
  py=python3
elif command -v python >/dev/null 2>&1; then
  py=python
else
  echo "check-github-actions.sh: python3 not found" >&2
  exit 2
fi
if ! "$py" -c 'import yaml' >/dev/null 2>&1; then
  echo "check-github-actions.sh: PyYAML is required (python3 -m pip install pyyaml)" >&2
  exit 2
fi
exec "$py" "$here/../scripts/check.py" "$repo"
