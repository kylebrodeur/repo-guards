# github-actions guard pack

The first self-contained guard pack from repo-guards: the workflow-contract
gate (`github_actions`), its runtime support, tests/fixtures, skill, hooks,
and a selective setup entrypoint. Everything needed to check GitHub Actions
workflows lives in this directory and runs without the rest of repo-guards.

## Checks

| Check | Red when | Green when |
| --- | --- | --- |
| Nested-source verification | a lock/verification command runs before the nested checkouts it inspects and never after | it runs after the nested checkouts |
| Tag fetching | a step verifies a static tag no checkout ref or `--tags`/`refs/tags/` fetch provided | the tag is fetched first, or the tag is dynamic/placeholder |
| Checkout credentials | git fetch/push against a path deauthorized by `persist-credentials: false` | the op precedes the deauth, or credentials are re-established |
| Private git deps | a package-manager install pulls a GitHub-source dependency with no visible authentication | same-step or earlier credential setup, or the dep is declared public |
| Playwright/runner compatibility | an exact pin older than the image's first supported release with `playwright install` on `ubuntu-26.04` (1.58.2 red, 1.61.0+ green) | any dynamic runner, range/unknown pin, or supported pair |
| Browser no-redownload | `gh_existing_browser_paths` (existing entry) or `PLAYWRIGHT_EXECUTABLE_PATH` is provisioned and the job still downloads Chromium | no provisioned browser (download allowed, subject to compatibility), executable-path reuse without download, or a different runtime download |

Boundary: a static guard is not a substitute for a real green GitHub Actions
run. Every finding names the workflow path and the step (index and name).

## Layout

- `guard.json` - pack manifest: name, entrypoint, runtime/dependencies, selected files.
- `scripts/check.py` - standalone entrypoint (PyYAML only).
- `scripts/repoguards/` - the guard implementation and its runtime support,
  byte-identical to repo-guards' `repoguards/` sources (drift is a test failure).
- `tests/fixtures/` - workflow and manifest fixtures (red and green shapes).
- `skills/github-actions/SKILL.md` - the consumer-facing skill.
- `hooks/` - local command, CI workflow snippet, consumer config example.
- `setup.py` - selective provisioning into a consumer at a pinned revision.
- `docs/SETUP.md` - setup and wiring how-to.

## Quick start

```sh
uv run --no-project python setup.py --target /path/to/consumer --revision <rev>
uv run --no-project --with "pyyaml>=6.0" python scripts/check.py /path/to/consumer
```

Setup copies only the files `guard.json` selects, installs the skill at the
consumer's `.claude/skills/`, prints every destination, and enables nothing.
Selection: `--only github_actions` (CLI) beats config `gates = [...]` beats
all gates; `--only` + `--except` together and unknown gate names are refused.
