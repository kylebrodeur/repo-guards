"""The github-actions pack's uv execution and source-drift contracts.

`guards/github-actions/scripts/repoguards/github_actions.py` must be a
byte-identical copy of `repoguards/github_actions.py`. The standalone
entrypoint runs through uv against the pack's own fixtures.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "guards" / "github-actions"
FIXTURES = PACK / "tests" / "fixtures"


def test_ci_snippet_uses_uv_for_bootstrap_and_check():
    snippet = (PACK / "hooks" / "ci-snippet.yml").read_text()
    assert "uses: astral-sh/setup-uv@v10.4.2" in snippet
    assert 'uv run --no-project --with "pyyaml>=6.0" python tools/guards/github-actions/scripts/check.py .' in snippet
    assert "pip install" not in snippet


def test_local_hook_requires_uv():
    hook = (PACK / "hooks" / "check-github-actions.sh").read_text()
    assert "command -v uv" in hook
    assert 'exec uv run --no-project --with "pyyaml>=6.0" python' in hook
    assert "pip install" not in hook


def test_local_hook_runs_without_shell_redirection(tmp_path):
    repo = fixture_repo(tmp_path, "playwright-1.62-ubuntu-26.04.yml", "package-playwright-1.62.0.json")
    result = subprocess.run(
        [str(PACK / "hooks" / "check-github-actions.sh"), str(repo)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "github_actions: ok" in result.stdout
    assert not (Path.cwd() / "=6.0").exists()


def test_standalone_entrypoint_documents_uv():
    entrypoint = (PACK / "scripts" / "check.py").read_text()
    assert 'uv run --no-project --with \\"pyyaml>=6.0\\" python check.py' in entrypoint
    assert "pip install" not in entrypoint


def test_setup_documents_uv_no_project():
    assert "uv run --no-project python setup.py" in (PACK / "setup.py").read_text()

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
        ["uv", "run", "--no-project", "--with", "pyyaml>=6.0", "python", str(PACK / "scripts" / "check.py"), str(repo)],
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
