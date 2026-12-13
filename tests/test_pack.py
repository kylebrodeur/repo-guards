"""The pack is self-contained and stays identical to the verified source.

`guards/github-actions/scripts/repoguards/github_actions.py` must be a
byte-identical copy of `repoguards/github_actions.py`: the pack is the
vendoring unit consumers pin, and this test is the contract that catches
drift between the two. The standalone entrypoint runs against the pack's
own fixtures with no dependency on the full repo-guards package.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "guards" / "github-actions"
FIXTURES = PACK / "tests" / "fixtures"


def test_pack_implementation_is_the_verified_source():
    source = (ROOT / "repoguards" / "github_actions.py").read_text()
    packed = (PACK / "scripts" / "repoguards" / "github_actions.py").read_text()
    assert packed == source


def fixture_repo(tmp_path: Path, workflow: str, package: str) -> Path:
    repo = tmp_path / "consumer"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".repolice.toml").write_text('owner = "o"\nrepo = "consumer"\n')
    shutil.copy(FIXTURES / workflow, repo / ".github" / "workflows" / "check.yml")
    shutil.copy(FIXTURES / package, repo / "package.json")
    return repo


def run_check(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(PACK / "scripts" / "check.py"), str(repo)],
        capture_output=True,
        text=True,
    )


def test_standalone_check_flags_the_pinned_playwright_pair(tmp_path):
    repo = fixture_repo(tmp_path, "playwright-1.58-ubuntu-26.04.yml", "package-playwright-1.58.2.json")
    result = run_check(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "cannot install browsers on ubuntu-26.04" in result.stdout


def test_standalone_check_green_for_the_supported_pair(tmp_path):
    repo = fixture_repo(tmp_path, "playwright-1.62-ubuntu-26.04.yml", "package-playwright-1.62.0.json")
    result = run_check(repo)
    assert result.returncode == 0, result.stdout + result.stderr
