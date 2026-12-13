#!/bin/sh
# Local command: run the github-actions guard over this repo before pushing
# workflow changes. Install as .git/hooks/pre-push (or invoke from a task
# runner). Exit 2 on a missing uv runtime; never silently pass.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo=${1:-.}
if ! command -v uv >/dev/null 2>&1; then
  echo "check-github-actions.sh: uv is required" >&2
  exit 2
fi
exec uv run --no-project --with "pyyaml>=6.0" python "$here/../scripts/check.py" "$repo"
