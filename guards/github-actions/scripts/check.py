#!/usr/bin/env python3
"""github-actions guard pack: the workflow-contract gate as a standalone entrypoint.

    uv run --no-project --with \"pyyaml>=6.0\" python check.py <repo> [--config <path>]

Runs ONLY this pack's gate over <repo>'s .github/workflows/*.yml|*.yaml and
prints each finding. Exit codes: 0 green, 1 findings, 2 usage/config error.

Static checks supplement a real GitHub Actions run; they never replace it.

Dependency: PyYAML only (stdlib + `import yaml`); no repo-guards package,
no network, no other gates. Vendored from repo-guards at the pinned
revision recorded in tools/guards/github-actions.json.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import yaml  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - runtime guard
    print("check.py: run with uv: uv run --no-project --with \"pyyaml>=6.0\" python check.py <repo>", file=sys.stderr)
    raise SystemExit(2) from None

from repoguards import github_actions
from repoguards.config import Config


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    config_path: str | None = None
    if "--config" in args:
        i = args.index("--config")
        if i + 1 >= len(args):
            print("check.py: --config needs a path", file=sys.stderr)
            return 2
        config_path = args[i + 1]
        del args[i : i + 2]
    if len(args) != 1:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    repo = Path(args[0]).resolve()
    try:
        cfg = Config.load(repo, Path(config_path) if config_path else None)
    except (FileNotFoundError, ValueError) as exc:
        print(f"check.py: {exc}", file=sys.stderr)
        return 2
    result = github_actions.check(repo, cfg)
    state = "ok" if result else "FAIL"
    print(f"github_actions: {state}")
    for finding in result.findings:
        print(f"  - {finding}")
    return 0 if result else 1


if __name__ == "__main__":
    raise SystemExit(main())
