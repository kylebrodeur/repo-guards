#!/usr/bin/env python3
"""Provision ONLY the github-actions guard pack into a consumer repo.

    uv run --no-project python setup.py --target <consumer-repo> [--revision <rev>]
                     [--with-ci] [--overwrite-skill]

Copies the files `guard.json` selects (and nothing else) into the
consumer, installs the guard's skill at the consumer's real agent-skill
location, and records the pinned source revision. It enables NOTHING:
no gate is active and no CI hook exists until the consumer wires them.
Destinations and the CI-wiring state are printed on success.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

PACK = Path(__file__).resolve().parent
CODE_ROOT = Path("tools/guards/github-actions")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="setup.py", description="vendor the github-actions guard pack (enables nothing)"
    )
    parser.add_argument("--target", required=True, help="the consumer repo root")
    parser.add_argument("--revision", default="unknown", help="the source revision being pinned")
    parser.add_argument("--with-ci", action="store_true", help="also copy the CI workflow snippet (still not enabled)")
    parser.add_argument("--overwrite-skill", action="store_true", help="replace an existing consumer skill copy")
    args = parser.parse_args(argv)

    target = Path(args.target).resolve()
    if not target.is_dir():
        print(f"setup.py: target is not a directory: {target}", file=sys.stderr)
        return 2
    man = json.loads((PACK / "guard.json").read_text())

    skill_src = PACK / man["skill"]["src"]
    skill_dest = target / man["skill"]["dest"]
    if skill_dest.exists() and not args.overwrite_skill:
        print(
            f"setup.py: {skill_dest} already exists; refusing to overwrite a consumer skill "
            "(re-run with --overwrite-skill to replace it explicitly)",
            file=sys.stderr,
        )
        return 1

    copied: list[str] = []
    for entry in man["files"]:
        dest = entry["dest"]
        (target / dest).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PACK / entry["src"], target / dest)
        copied.append(dest)
    config_dest = man["config_example"]["dest"]
    (target / config_dest).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PACK / man["config_example"]["src"], target / config_dest)
    copied.append(config_dest)

    skill_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(skill_src, skill_dest)
    copied.append(man["skill"]["dest"])

    ci_enabled = "no"
    if args.with_ci:
        ci_dest = man["ci_snippet"]["dest"]
        (target / ci_dest).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PACK / man["ci_snippet"]["src"], target / ci_dest)
        copied.append(ci_dest)
        ci_enabled = "yes"

    record_dest = f"tools/guards/{man['pack']}.json"
    record_path = target / record_dest
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(
        json.dumps(
            {
                "pack": man["pack"],
                "revision": args.revision,
                "entrypoint": man["entrypoint"],
                "files": copied,
            },
            indent=2,
        )
        + "\n"
    )

    print(f"code destination: {CODE_ROOT.as_posix()}")
    print(f"skill destination: {man['skill']['dest']}")
    print(f"config destination: {config_dest}")
    print(f"CI wiring enabled: {ci_enabled}")
    print(f"revision pinned: {args.revision}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
