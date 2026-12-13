"""The github-actions gate contract: predictable workflow failures are
caught before push, with workflow path and step identity in every finding.

Each red fixture reproduces a real CI failure class; each green fixture
is the corrected shape that actually runs green in GitHub Actions.
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

from repoguards import github_actions, release
from repoguards.config import Config


def wf(repo: Path, name: str, text: str) -> None:
    target = repo / ".github" / "workflows"
    target.mkdir(parents=True, exist_ok=True)
    (target / name).write_text(dedent(text))


def cfg(**kw) -> Config:
    return Config(owner="o", repo="myrepo", **kw)


class TestParseability:
    def test_unparseable_workflow_reported(self, repo: Path):
        wf(repo, "broken.yml", "jobs: [\n  unclosed\n")
        result = github_actions.check(repo, cfg())
        assert not result
        assert any(f.startswith(".github/workflows/broken.yml:") and "not parseable" in f for f in result.findings)

    def test_non_mapping_document_reported(self, repo: Path):
        wf(repo, "list.yaml", "- just\n- a list\n")
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("top level must be a mapping" in f for f in result.findings)

    def test_jobs_must_be_a_mapping(self, repo: Path):
        wf(repo, "jobs.yml", "jobs:\n  - a\n  - b\n")
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("`jobs` must be a mapping" in f for f in result.findings)

    def test_workflow_without_jobs_is_green(self, repo: Path):
        # a reusable-workflow stub (workflow_call only) has nothing to inspect
        wf(repo, "stub.yml", "on: workflow_call\n")
        assert github_actions.check(repo, cfg()).ok

    def test_anchors_and_aliases_parse(self, repo: Path):
        wf(
            repo,
            "anchored.yml",
            """
            on: push
            jobs:
              verify:
                steps:
                  - &base
                    name: Shared
                    run: echo hi
                  - <<: *base
                    name: Copy
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_repo_without_workflows_is_green(self, repo: Path):
        assert github_actions.check(repo, cfg()).ok


class TestShape:
    def test_steps_must_be_a_sequence(self, repo: Path):
        wf(repo, "shape.yml", "jobs:\n  verify:\n    steps: nope\n")
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("`steps` must be a sequence" in f for f in result.findings)

    def test_step_must_be_a_mapping_with_uses_or_run(self, repo: Path):
        wf(repo, "shape.yml", "jobs:\n  verify:\n    steps:\n      - 17\n")
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("step 1 must be a mapping with `uses` or `run`" in f for f in result.findings)

    def test_run_must_be_a_string_and_finding_names_the_step(self, repo: Path):
        wf(
            repo,
            "shape.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Fine
                    run: echo hi
                  - name: Broken one
                    run:
                      nested: mapping
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        finding = next(f for f in result.findings if "`run` must be a string" in f)
        assert ".github/workflows/shape.yml" in finding
        assert "job 'verify'" in finding
        assert "step 2" in finding
        assert "Broken one" in finding

    def test_unpinned_uses_ref_reported(self, repo: Path):
        wf(repo, "pin.yml", "jobs:\n  verify:\n    steps:\n      - uses: actions/checkout\n")
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("unpinned `uses`" in f for f in result.findings)

    def test_missing_local_action_reported(self, repo: Path):
        wf(repo, "local.yml", "jobs:\n  verify:\n    steps:\n      - uses: ./.github/actions/nope\n")
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("local action ./.github/actions/nope not found" in f for f in result.findings)

    def test_existing_local_action_ok(self, repo: Path):
        action = repo / ".github" / "actions" / "real"
        action.mkdir(parents=True)
        (action / "action.yml").write_text('name: "real"\nruns:\n  using: composite\n  steps: []\n')
        wf(repo, "local.yml", "jobs:\n  verify:\n    steps:\n      - uses: ./.github/actions/real\n")
        assert github_actions.check(repo, cfg()).ok


class TestCredentialBoundary:
    """A checkout deauthenticated mid-job must not be git fetched/pushed later."""

    REMOVAL = """
        jobs:
          verify:
            steps:
              - name: Check out the control plane
                uses: actions/checkout@v7
              - name: Check out the private package
                uses: actions/checkout@v7
                with:
                  repository: example/lib-a
                  token: ${{ secrets.READ_TOKEN }}
                  persist-credentials: false
                  path: packages/a
              - name: Remove the stored credentials
                run: git config --global --unset-all url."https://x-access-token:${READ_TOKEN}@github.com/".insteadOf
    """

    def test_fetch_after_credential_removal_reported(self, repo: Path):
        wf(
            repo,
            "creds.yml",
            self.REMOVAL
            + """
              - name: Fetch the locked revision
                run: git -C packages/a fetch --no-tags origin main
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        finding = next(f for f in result.findings if "fetch" in f and "credentials were removed" in f)
        assert ".github/workflows/creds.yml" in finding
        assert "step 4" in finding
        assert "Fetch the locked revision" in finding
        assert "step 3" in finding  # the removal step is named too

    def test_push_after_credential_removal_reported(self, repo: Path):
        wf(
            repo,
            "creds.yml",
            self.REMOVAL
            + """
              - name: Tag the package
                run: git -C packages/a push origin v1.2.3
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("push" in f and "credentials were removed" in f for f in result.findings)

    def test_fetch_before_credential_removal_ok(self, repo: Path):
        wf(
            repo,
            "creds.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out the control plane
                    uses: actions/checkout@v7
                  - name: Check out the private package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      token: ${{ secrets.READ_TOKEN }}
                      persist-credentials: false
                      path: packages/a
                  - name: Fetch the locked revision
                    run: git -C packages/a fetch --no-tags origin main
                  - name: Remove the stored credentials
                    run: git config --global --unset-all url."https://x-access-token:${READ_TOKEN}@github.com/".insteadOf
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_persist_credentials_true_with_later_removal_ok(self, repo: Path):
        wf(
            repo,
            "creds.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out the private package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      token: ${{ secrets.READ_TOKEN }}
                      path: packages/a
                  - name: Fetch the locked revision
                    run: git -C packages/a fetch --no-tags origin main
                  - name: Remove the stored credentials
                    run: git config --global --unset-all url."https://x-access-token:${READ_TOKEN}@github.com/".insteadOf
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_reset_without_a_token_is_not_a_removal(self, repo: Path):
        # persist-credentials: false without a token input only resets the
        # extra-header credential; a later fetch of a public package is fine
        wf(
            repo,
            "creds.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out the private package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      persist-credentials: false
                      path: packages/a
                  - name: Remove the stored credentials
                    run: git config --global --unset-all url."https://x-access-token:${READ_TOKEN}@github.com/".insteadOf
                  - name: Fetch the locked revision
                    run: git -C packages/a fetch --no-tags origin main
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_unrelated_git_directory_ok(self, repo: Path):
        wf(
            repo,
            "creds.yml",
            self.REMOVAL
            + """
              - name: Fetch something unrelated
                run: git -C packages/other fetch --no-tags origin main
            """,
        )
        assert github_actions.check(repo, cfg()).ok


class TestNestedVerification:
    """A lock/verification command that inspects nested checkouts must run
    after those checkouts exist."""

    def test_lock_check_before_nested_checkouts_reported(self, repo: Path):
        wf(
            repo,
            "nested.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out the control plane
                    uses: actions/checkout@v7
                  - name: Read the source lock
                    run: node tools/check-upstream-lock.mjs --ci
                  - name: Check out the nested package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      path: packages/a
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        finding = next(f for f in result.findings if "check-upstream-lock.mjs" in f)
        assert ".github/workflows/nested.yml" in finding
        assert "step 2" in finding
        assert "Read the source lock" in finding
        assert "before the nested source checkouts" in finding

    def test_lock_check_after_nested_checkouts_ok(self, repo: Path):
        wf(
            repo,
            "nested.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out the control plane
                    uses: actions/checkout@v7
                  - name: Check out the nested package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      path: packages/a
                  - name: Read the source lock
                    run: node tools/check-upstream-lock.mjs --ci
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_unrecognized_command_before_checkouts_ok(self, repo: Path):
        wf(
            repo,
            "nested.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out the control plane
                    uses: actions/checkout@v7
                  - name: Sync something
                    run: node tools/sync-thing.mjs
                  - name: Check out the nested package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      path: packages/a
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_nested_lock_script_is_configurable(self, repo: Path):
        text = """
            jobs:
              verify:
                steps:
                  - name: Verify the source lock
                    run: node tools/verify-source-lock.mjs
                  - name: Check out the nested package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      path: packages/a
        """
        wf(repo, "nested.yml", text)
        # not the default rule: unrecognized command shape
        assert github_actions.check(repo, cfg()).ok
        result = github_actions.check(repo, cfg(gh_nested_lock_scripts=("verify-source-lock.mjs",)))
        assert not result
        assert any("verify-source-lock.mjs" in f and "before the nested source checkouts" in f for f in result.findings)


class TestPrivateDependencyInstall:
    """A private git dependency needs visible authentication in the step or
    an earlier visible credential configuration. Visibility is config, not
    guesswork: `gh_private_repos` / `gh_public_repos` say what is what, and a
    `github.com/...git` URL is a git dependency by construction."""

    def test_git_dependency_without_auth_reported(self, repo: Path):
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the locked workspace
                    run: npm install git+https://github.com/example/lib-a.git
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        finding = next(f for f in result.findings if "example/lib-a" in f)
        assert "no visible authentication" in finding
        assert ".github/workflows/deps.yml" in finding
        assert "step 2" in finding
        assert "Install the locked workspace" in finding

    def test_configured_private_dependency_without_auth_reported(self, repo: Path):
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the locked workspace
                    run: pnpm add example/lib-a
            """,
        )
        result = github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",)))
        assert not result
        assert any("example/lib-a" in f and "no visible authentication" in f for f in result.findings)

    def test_unconfigured_short_spec_is_not_guessed_private(self, repo: Path):
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the locked workspace
                    run: pnpm add example/lib-a
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_insteadof_auth_in_the_same_step_ok(self, repo: Path):
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the locked workspace
                    env:
                      READ_TOKEN: ${{ secrets.READ_TOKEN }}
                    run: |
                      git config --global url."https://x-access-token:${READ_TOKEN}@github.com/".insteadOf "https://github.com/"
                      pnpm add example/lib-a
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok

    def test_earlier_credential_configuration_ok(self, repo: Path):
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Authenticate git
                    run: git config --global url."https://x-access-token:${READ_TOKEN}@github.com/".insteadOf "https://github.com/"
                  - name: Install the locked workspace
                    run: pnpm add example/lib-a
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok

    def test_declared_public_git_dependency_ok(self, repo: Path):
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the locked workspace
                    run: npm install git+https://github.com/example/lib-a.git
            """,
        )
        assert github_actions.check(repo, cfg(gh_public_repos=("example/lib-a",))).ok

    def test_registry_install_without_private_deps_ok(self, repo: Path):
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the locked workspace
                    run: pnpm install --frozen-lockfile
            """,
        )
        assert github_actions.check(repo, cfg()).ok


class TestTagVerification:
    """A tag verified in a step must be fetched by checkout or by an explicit
    tag fetch in the job."""

    def test_tag_verification_without_a_tag_fetch_reported(self, repo: Path):
        wf(
            repo,
            "tags.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                    with:
                      ref: v1.2.3
                  - name: Verify the release tag
                    run: node tools/verify-tag.mjs v1.2.3
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        finding = next(f for f in result.findings if "v1.2.3" in f and "without a tag fetch" in f)
        assert ".github/workflows/tags.yml" in finding
        assert "step 2" in finding
        assert "Verify the release tag" in finding

    def test_rev_parse_of_an_unfetched_tag_reported(self, repo: Path):
        wf(
            repo,
            "tags.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Resolve the tag object
                    run: git rev-parse "v1.2.3^{commit}"
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("v1.2.3" in f and "without a tag fetch" in f for f in result.findings)

    def test_checkout_with_fetch_tags_ok(self, repo: Path):
        wf(
            repo,
            "tags.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                    with:
                      ref: v1.2.3
                      fetch-tags: true
                  - name: Verify the release tag
                    run: node tools/verify-tag.mjs v1.2.3
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_checkout_full_history_ok(self, repo: Path):
        wf(
            repo,
            "tags.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                    with:
                      fetch-depth: 0
                  - name: Verify the release tag
                    run: node tools/verify-tag.mjs v1.2.3
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_later_explicit_tag_fetch_ok(self, repo: Path):
        wf(
            repo,
            "tags.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Verify the release tag
                    run: node tools/verify-tag.mjs v1.2.3
                  - name: Fetch the tag
                    run: git fetch --no-tags origin refs/tags/v1.2.3:refs/tags/v1.2.3
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_earlier_tag_fetch_ok(self, repo: Path):
        wf(
            repo,
            "tags.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Fetch the tags
                    run: git fetch --tags origin
                  - name: Verify the release tag
                    run: node tools/verify-tag.mjs v1.2.3
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_dynamic_or_placeholder_tag_not_flagged(self, repo: Path):
        # a placeholder or an expression-derived tag is not a static tag claim
        wf(
            repo,
            "tags.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Verify whatever was locked
                    run: node tools/verify-tag.mjs latest
            """,
        )
        assert github_actions.check(repo, cfg()).ok


class TestWiring:
    def test_gate_registered_in_check(self):
        from repoguards import cli

        assert "github_actions" in cli.GUARDS

    def test_gate_in_the_release_battery_and_red_when_red(self, repo: Path):
        entries = dict(release.gates(repo, cfg(), "v0.1.1"))
        assert "gate: github-actions" in entries
        assert entries["gate: github-actions"].ok  # no workflows in the fixture
        wf(
            repo,
            "bad.yml",
            "jobs:\n  verify:\n    steps:\n      - name: Broken\n        run:\n          nested: mapping\n",
        )
        entries = dict(release.gates(repo, cfg(), "v0.1.1"))
        assert not entries["gate: github-actions"].ok

    def test_healthy_workflow_is_green(self, repo: Path):
        wf(
            repo,
            "ci.yml",
            """
            on: push
            jobs:
              test:
                runs-on: ubuntu-latest
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Tests
                    run: uv run pytest tests -q
            """,
        )
        assert github_actions.check(repo, cfg()).ok
