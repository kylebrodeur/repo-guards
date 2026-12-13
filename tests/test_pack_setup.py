"""The github-actions pack's selective provisioning contract.

The setup entrypoint copies ONLY the pack's selected content into a
consumer, installs the skill at the consumer's real agent-skill location
(`.claude/skills/`), records the pinned source revision, and enables
nothing: no gate is active and no CI wiring exists until the consumer
asks for it.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

PACK = Path(__file__).resolve().parents[1] / "guards" / "github-actions"
PIN = "v0.2.0-pin"


def run_setup(target: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "python",
            str(PACK / "setup.py"),
            "--target",
            str(target),
            "--revision",
            PIN,
            *args,
        ],
        capture_output=True,
        text=True,
    )


def consumer(tmp_path: Path) -> Path:
    target = tmp_path / "consumer"
    target.mkdir()
    return target


def manifest() -> dict:
    return json.loads((PACK / "guard.json").read_text())


def test_setup_copies_only_selected_pack_content(tmp_path):
    target = consumer(tmp_path)
    result = run_setup(target)
    assert result.returncode == 0, result.stderr
    code = target / "tools" / "guards" / "github-actions"
    assert (code / "scripts" / "check.py").is_file()
    assert (code / "scripts" / "repoguards" / "github_actions.py").is_file()
    assert (code / "scripts" / "repoguards" / "config.py").is_file()
    man = manifest()
    expected = {entry["dest"] for entry in man["files"]}
    expected |= {man["skill"]["dest"], man["config_example"]["dest"], "tools/guards/github-actions.json"}
    actual = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
    assert actual == expected


def test_skill_lands_in_the_consumer_skill_location(tmp_path):
    target = consumer(tmp_path)
    assert run_setup(target).returncode == 0
    skill = target / ".claude" / "skills" / "github-actions" / "SKILL.md"
    assert skill.is_file()
    assert skill.read_text() == (PACK / "skills" / "github-actions" / "SKILL.md").read_text()


def test_no_unrelated_skill_or_gate_is_copied(tmp_path):
    target = consumer(tmp_path)
    assert run_setup(target).returncode == 0
    skills = sorted(p.name for p in (target / ".claude" / "skills").iterdir())
    assert skills == ["github-actions"]
    tools = sorted(p.name for p in (target / "tools" / "guards").iterdir() if p.is_dir())
    assert tools == ["github-actions"]


def test_setup_prints_destinations(tmp_path):
    target = consumer(tmp_path)
    result = run_setup(target)
    assert result.returncode == 0, result.stderr
    man = manifest()
    assert "code destination: tools/guards/github-actions" in result.stdout
    assert f"skill destination: {man['skill']['dest']}" in result.stdout
    assert f"config destination: {man['config_example']['dest']}" in result.stdout
    assert "CI wiring enabled: no" in result.stdout


def test_setup_enables_nothing(tmp_path):
    target = consumer(tmp_path)
    assert run_setup(target).returncode == 0
    assert not (target / ".repolice.toml").exists()
    assert not (target / ".github").exists()
    example = target / manifest()["config_example"]["dest"]
    active = [
        line
        for line in example.read_text().splitlines()
        if line.strip().startswith("gates") and not line.strip().startswith("#")
    ]
    assert active == []


def test_existing_consumer_skill_is_not_overwritten(tmp_path):
    target = consumer(tmp_path)
    skill = target / ".claude" / "skills" / "github-actions" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("consumer skill\n")
    result = run_setup(target)
    assert result.returncode != 0
    assert "SKILL.md" in result.stderr
    assert skill.read_text() == "consumer skill\n"


def test_overwrite_skill_is_explicit_opt_in(tmp_path):
    target = consumer(tmp_path)
    skill = target / ".claude" / "skills" / "github-actions" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("consumer skill\n")
    result = run_setup(target, "--overwrite-skill")
    assert result.returncode == 0, result.stderr
    assert skill.read_text() == (PACK / "skills" / "github-actions" / "SKILL.md").read_text()


def test_ci_wiring_is_opt_in(tmp_path):
    target = consumer(tmp_path)
    result = run_setup(target, "--with-ci")
    assert result.returncode == 0, result.stderr
    man = manifest()
    assert (target / man["ci_snippet"]["dest"]).is_file()
    assert "CI wiring enabled: yes" in result.stdout


def test_vendored_revision_is_recorded(tmp_path):
    target = consumer(tmp_path)
    assert run_setup(target).returncode == 0
    man = manifest()
    record = json.loads((target / "tools" / "guards" / "github-actions.json").read_text())
    assert record["pack"] == "github-actions"
    assert record["revision"] == PIN
    assert record["files"] == [entry["dest"] for entry in man["files"]] + [
        man["config_example"]["dest"],
        man["skill"]["dest"],
    ]
