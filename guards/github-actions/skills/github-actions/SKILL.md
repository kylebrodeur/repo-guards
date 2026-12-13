---
name: github-actions
description: Use when wiring or verifying the repo-guards github_actions gate in a consumer, especially private Git dependency installs, exact tag fetching, Playwright/Chromium runner compatibility, and real GitHub CI proof.
---

# Verify GitHub Actions with repo-guards

Use the `github_actions` gate before pushing workflow changes or cutting a
release. Static checks supplement a real GitHub run; they never replace it.

## What the gate covers

- Nested-source verification before required checkouts.
- Tag verification without an available tag object.
- Private checkout fetch/push after `persist-credentials: false`.
- Private Git dependency installation without visible authentication.
- Playwright pinned too old for its runner image (1.58.2 + ubuntu-26.04 is
  red; 1.58.2 + ubuntu-24.04 green; 1.61.0+ + ubuntu-26.04 green; a dynamic
  runner or a range/unknown version is never a finding).
- Browser re-download while a provisioned browser exists
  (`gh_existing_browser_paths`, or a supplied `PLAYWRIGHT_EXECUTABLE_PATH`
  together with a fresh download).

## Run it

Select ONLY this gate (precedence: `--only` > config `gates` > all):

```sh
uv run --no-project --with "pyyaml>=6.0" python tools/guards/github-actions/scripts/check.py .
```

With the full repo-guards CLI:

```sh
uv run --project tools/repo-guards guv check . --only github_actions
```

## Consumer configuration

`.repolice.toml` declares the repo identity and explicit source visibility.
Never infer that a registry package is private from its name: the guard
requires a GitHub source form in the relevant manifest or lockfile.

```toml
owner = "OWNER"
repo = "REPO"
gh_private_repos = ["OWNER/private-package"]
gh_public_repos = ["OWNER/public-package"]
gh_nested_lock_scripts = ["check-upstream-lock.mjs"]
gh_existing_browser_paths = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
```

## Private dependency installation

A normal `actions/checkout` token authenticates operations in that checkout,
not arbitrary clones made by dependency installers. A plain install of
private Git dependencies needs explicit credential setup in the install step
or an earlier visible setup step:

```yaml
env:
  SHOPFRONT_READ_TOKEN: ${{ secrets.SHOPFRONT_READ_TOKEN }}
run: |
  set -eu
  git config --global url."https://x-access-token:${SHOPFRONT_READ_TOKEN}@github.com/".insteadOf "https://github.com/"
  trap 'git config --global --unset-all url."https://x-access-token:${SHOPFRONT_READ_TOKEN}@github.com/".insteadOf || true' EXIT
  pnpm install --frozen-lockfile
```

Never print or commit the token. The default per-repo `GITHUB_TOKEN` cannot
read sibling private repositories.

## Precision rules

- Only actual package-manager install commands trigger manifest/lockfile
  inspection; `git fetch` and lock verification are not installs.
- Scope manifests to the step's `working-directory`, then job
  `defaults.run.working-directory`, then repo root. Match the package
  manager to its own ecosystem's manifests.
- `actions/checkout` with `persist-credentials: false` deauthenticates its
  path even without an explicit token input. Default path is `.`.
- A static tag in checkout `with.ref` counts as fetched; a commit-only
  checkout does not provide tag objects. Fetch locked tags explicitly.
- GitHub runs only direct `*.yml`/`*.yaml` files of `.github/workflows`.
- `playwright install-deps` installs system libraries only: it is not a
  browser download.

## Proof and handoff

After local green checks, push only with owner approval and watch the real
GitHub run with `gh run watch <id> --exit-status`. Record exact run IDs and
commits in the worklog. Setup and wiring detail: `docs/SETUP.md` in this
pack.
