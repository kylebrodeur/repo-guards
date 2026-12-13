# Setting up the github-actions guard pack in a consumer

Provisioning copies files and installs the skill. It activates nothing: no
gate runs and no CI hook exists until the consumer wires them.

## 1. Provision at a pinned revision

```sh
uv run --no-project python tools/guards/github-actions/setup.py --target /path/to/consumer --revision <rev>
```

Prints the code, skill and config destinations and whether CI wiring was
enabled. Copies only `guard.json`'s selected files plus:

- the skill to `.claude/skills/github-actions/SKILL.md` (the consumer's real
  agent-skill location, parents created; an existing skill is never
  overwritten without `--overwrite-skill`)
- the config example to `tools/guards/github-actions/repolice.example.toml`
- a vendored-revision record at `tools/guards/github-actions.json`
- with `--with-ci`: the CI workflow snippet (still not enabled)

## 2. Wire the config

Copy `tools/guards/github-actions/repolice.example.toml` to `.repolice.toml`
at the consumer root and edit it to the repo's real identity and declared
visibility (`gh_private_repos`, `gh_public_repos`,
`gh_nested_lock_scripts`, `gh_existing_browser_paths`).

Select ONLY this gate with `gates = ["github_actions"]` in `.repolice.toml`,
or pass `--only github_actions` on the command line. Precedence is
`--only` > config `gates` > all gates; `--only` + `--except` together and
unknown gate names are refused.

## 3. Run it locally

```sh
uv run --no-project --with "pyyaml>=6.0" python tools/guards/github-actions/scripts/check.py .
```

Exit 0 green, 1 findings, 2 usage/config error. The only runtime dependency
is PyYAML.

## 4. Wire CI (opt-in)

Copy `hooks/ci-snippet.yml` into `.github/workflows/` (or reuse the snippet
`setup.py --with-ci` dropped at
`.github/workflows/github-actions-guard.example.yml`) and adapt it to the
consumer's commands. Run the guard before package installation.

For a family control plane, repeat the check against each checked-out
package using `REPOLICE_CONFIG="$PWD/.repolice.toml"` so consumer
declarations remain available.

## 5. Prove it on GitHub

Push only with owner approval, then `gh run watch <id> --exit-status` and
read `--log-failed` for any failure. Record exact run IDs and commits.

## Notes

- The pack never enables a gate or a hook on its own; activation is always
  an explicit consumer edit.
- Do not hand-edit the vendored `scripts/repoguards/` sources in a consumer:
  they are pinned copies of the reviewed source. Fix upstream and re-provision
  at the new revision.
- Private git dependency auth, tag fetch rules and precision rules are in
  `skills/github-actions/SKILL.md`.
