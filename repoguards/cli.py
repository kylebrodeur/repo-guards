"""CLI: `guv` - the guards' entry point.

guv check   <path> [--only github_actions] [--except parity,prose]   run the selected gates
guv release <path> <version> [--cut]         the release flow (dry by default)
guv init    <path>                           write a starter .repolice.toml

Gate selection precedence: `--only` > config `gates` > all. `--only` and
`--except` are mutually exclusive; unknown gate names are refused rather
than silently ignored.
"""

import argparse
import sys
from pathlib import Path

from repoguards import ci, github_actions, lockfile_parity, parity, prose, release, version_class
from repoguards.config import DEFAULT_CONFIG_NAMES, Config, version_on_disk

GUARDS = {
    "parity": parity,
    "version_class": version_class,
    "lockfile_parity": lockfile_parity,
    "prose": prose,
    "github_actions": github_actions,
    "ci": ci,
}


def _parse_gate_names(raw: str, source: str) -> tuple[list[str], list[str]]:
    names = [name.strip() for name in raw.split(",") if name.strip()]
    unknown = [name for name in names if name not in GUARDS]
    return names, [f"{source}: unknown gate '{name}' (known: {', '.join(GUARDS)})" for name in unknown]


def cmd_check(args: argparse.Namespace) -> int:
    repo = Path(args.path).resolve()
    if args.only and args.except_:
        print("check: --only and --except are mutually exclusive", file=sys.stderr)
        return 2
    if args.only:
        names, errors = _parse_gate_names(args.only, "--only")
    else:
        names, errors = [], []
    skip, skip_errors = _parse_gate_names(args.except_ or "", "--except")
    errors.extend(skip_errors)
    if errors:
        for error in errors:
            print(f"check: {error}", file=sys.stderr)
        return 2
    cfg = Config.load(repo)
    if not names and cfg.gates:
        names, errors = _parse_gate_names(",".join(cfg.gates), "gates")
        if errors:
            for error in errors:
                print(f"check: {error}", file=sys.stderr)
            return 2
    selected = names or list(GUARDS)
    skip_set = set(skip) if not names else set()
    disk = version_on_disk(repo, cfg)
    failures = 0
    for name, guard in GUARDS.items():
        if name not in selected or name in skip_set:
            continue
        # version-class needs a REQUESTED version: in check-all mode it
        # runs only for a RELEASE CANDIDATE. Checking the disk version
        # against itself is meaningless (it IS the last tag); the finding
        # is a NOTE: unreleased content exists (release flow picks it).
        if name == "version_class":
            from repoguards.config import latest_tag

            if not disk or disk.lstrip("v") == (latest_tag(repo) or "").lstrip("v"):
                print("  version_class: (skipped: no release candidate; use the release flow)")
                continue
            result = guard.check(repo, cfg, disk)
        else:
            result = guard.check(repo, cfg)
        state = "ok" if result else "FAIL"
        print(f"  {name}: {state}")
        for finding in result.findings:
            print(f"    - {finding}")
        failures += 0 if result else 1
    return 1 if failures else 0


def cmd_release(args: argparse.Namespace) -> int:
    repo = Path(args.path).resolve()
    cfg = Config.load(repo)
    ok = release.run(repo, cfg, args.version, dry_run=not args.cut, yes=args.cut)
    return 0 if ok else 1


def cmd_init(args: argparse.Namespace) -> int:
    repo = Path(args.path).resolve()
    target = repo / DEFAULT_CONFIG_NAMES[0]
    if target.exists() and not args.force:
        print(f"refusing: {target} exists (--force to overwrite)")
        return 1
    target.write_text(_STARTER)
    print(f"wrote {target}; edit owner/notes_dir/version_files/ci to the repo's reality")
    return 0


_STARTER = """# repo-guards config (guv): edit to the repo's reality
owner = ""                # or derived from the origin remote
repo = ""                 # or the directory's GitHub name

notes_dir = "docs/releases"
notes_glob = "RELEASE-NOTES-{tag}.md"
version_files = ["pyproject.toml"]   # add server/pyproject.toml for multiproject
require_v_prefix = true

# ci = [                      # the VERBATIM commands from .github/workflows/ci.yml
#   "uv run pytest tests -q",
#   "uv run ruff check .",
# ]
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="guv", description="repo-guards: repo-discipline guards")
    sub = parser.add_subparsers(dest="command", required=True)
    check_p = sub.add_parser("check", help="run the selected gates")
    check_p.add_argument("path", nargs="?", default=".")
    check_p.add_argument("--only", help="comma-separated gate names to run (beats config `gates`)")
    check_p.add_argument("--except", dest="except_", help="comma-separated guard names to skip")
    check_p.set_defaults(func=cmd_check)
    release_p = sub.add_parser("release", help="the release flow (gates -> tag -> gh release -> parity)")
    release_p.add_argument("path")
    release_p.add_argument("version")
    release_p.add_argument("--cut", action="store_true", help="actually write (default: dry run)")
    release_p.set_defaults(func=cmd_release)
    init_p = sub.add_parser("init", help="write a starter config")
    init_p.add_argument("path")
    init_p.add_argument("--force", action="store_true")
    init_p.set_defaults(func=cmd_init)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
