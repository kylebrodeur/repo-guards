"""Gate selection contract: `--only`, config `gates`, precedence and refusal.

Precedence is --only > config gates > all. `--only` and `--except` are
mutually exclusive, unknown gate names are refused everywhere, and the
legacy `--except` filter keeps working unchanged.
"""

from __future__ import annotations

from pathlib import Path

from repoguards import cli

GATES = ("parity", "version_class", "lockfile_parity", "prose", "github_actions", "ci")


def write_cfg(repo: Path, text: str) -> None:
    (repo / ".repolice.toml").write_text(text)


class TestOnly:
    def test_only_runs_the_named_gate(self, repo: Path, capsys):
        assert cli.main(["check", str(repo), "--only", "github_actions"]) == 0
        out = capsys.readouterr().out
        assert "  github_actions: ok" in out
        assert "  prose:" not in out
        assert "  parity:" not in out

    def test_only_and_except_refused(self, repo: Path, capsys):
        assert cli.main(["check", str(repo), "--only", "github_actions", "--except", "prose"]) == 2
        assert "--only" in capsys.readouterr().err

    def test_unknown_only_gate_refused(self, repo: Path, capsys):
        assert cli.main(["check", str(repo), "--only", "github_actions,bogus"]) == 2
        assert "bogus" in capsys.readouterr().err


class TestConfigGates:
    def test_config_gates_select(self, repo: Path, capsys):
        write_cfg(repo, 'owner = "o"\nrepo = "myrepo"\ngates = ["github_actions"]\n')
        assert cli.main(["check", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "  github_actions: ok" in out
        assert "  prose:" not in out

    def test_only_beats_config_gates(self, repo: Path, capsys):
        write_cfg(repo, 'owner = "o"\nrepo = "myrepo"\ngates = ["prose"]\n')
        assert cli.main(["check", str(repo), "--only", "github_actions"]) == 0
        out = capsys.readouterr().out
        assert "  github_actions: ok" in out
        assert "  prose:" not in out

    def test_unknown_config_gate_refused(self, repo: Path, capsys):
        write_cfg(repo, 'owner = "o"\nrepo = "myrepo"\ngates = ["bogus"]\n')
        assert cli.main(["check", str(repo)]) == 2
        assert "bogus" in capsys.readouterr().err


class TestLegacyExcept:
    def test_except_still_skips_the_named_gates(self, repo: Path, capsys):
        skip = ",".join(gate for gate in GATES if gate != "github_actions")
        assert cli.main(["check", str(repo), "--except", skip]) == 0
        out = capsys.readouterr().out
        assert "  github_actions: ok" in out
        for gate in GATES:
            if gate != "github_actions":
                assert f"  {gate}:" not in out

    def test_unknown_except_gate_refused(self, repo: Path, capsys):
        assert cli.main(["check", str(repo), "--except", "bogus"]) == 2
        assert "bogus" in capsys.readouterr().err
