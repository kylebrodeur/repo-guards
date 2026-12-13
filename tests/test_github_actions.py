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


def manifest(repo: Path, name: str, text: str) -> None:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dedent(text))


PLAYWRIGHT_PIN = '{"name": "myrepo", "devDependencies": {"@playwright/test": "1.58.2"}}'


def fake_browser(repo: Path) -> str:
    """A provisioned browser executable on THIS machine: the fixture's
    stand-in for the local host's
    /Applications/Google Chrome.app/Contents/MacOS/Google Chrome that the
    kb-linktree readiness command uses. The reuse rule fires only for
    configured paths that actually exist."""
    path = repo / "provisioned" / "chrome"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return str(path)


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

    def test_default_token_deauth_needs_no_explicit_token_or_removal(self, repo: Path):
        # actions/checkout uses the default token when no token input exists,
        # so persist-credentials: false deauthenticates the checkout path with
        # or without a token input and with NO separate cleanup step: a later
        # git fetch against it cannot authenticate.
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
                  - name: Fetch the locked revision
                    run: git -C packages/a fetch --no-tags origin main
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        finding = next(f for f in result.findings if "fetch" in f and "credentials were removed" in f)
        assert ".github/workflows/creds.yml" in finding
        assert "step 2" in finding
        assert "Fetch the locked revision" in finding
        assert "step 1" in finding  # the deauthenticating checkout is named too

    def test_plain_git_push_after_default_path_deauth_reported(self, repo: Path):
        # the default checkout path is `.`; a plain git push is an operation
        # against it
        wf(
            repo,
            "creds.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out the control plane
                    uses: actions/checkout@v7
                    with:
                      persist-credentials: false
                  - name: Push the release commit
                    run: git push origin main
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        finding = next(f for f in result.findings if "push" in f and "credentials were removed" in f)
        assert "step 2" in finding
        assert "Push the release commit" in finding

    def test_cd_git_op_against_deauthed_path_reported(self, repo: Path):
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
                  - name: Fetch the locked revision
                    run: cd packages/a && git fetch --no-tags origin main
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        assert any("fetch" in f and "packages/a" in f and "credentials were removed" in f for f in result.findings)

    def test_cd_git_op_against_unrelated_path_ok(self, repo: Path):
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
                  - name: Fetch something unrelated
                    run: cd packages/other && git fetch --no-tags origin main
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

    def test_default_token_checkout_provides_auth_ok(self, repo: Path):
        # a normal checkout persists the default github.token: subsequent
        # git fetch/push of the checkout path authenticate without an
        # explicit token input
        wf(
            repo,
            "creds.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Check out the control plane
                    uses: actions/checkout@v7
                  - name: Fetch the locked revision
                    run: git fetch --no-tags origin main
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_explicit_reauth_restores_the_path_ok(self, repo: Path):
        # an explicit credential setup after the deauthenticating checkout
        # (an insteadOf rewrite against github.com) restores authentication
        # for a later git fetch against the path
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
                  - name: Re-authenticate git
                    run: git config --global url."https://x-access-token:${READ_TOKEN}@github.com/".insteadOf "https://github.com/"
                  - name: Fetch the locked revision
                    run: git -C packages/a fetch --no-tags origin main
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

    def test_different_script_after_checkouts_does_not_cover(self, repo: Path):
        # only the SAME script rerun after the nested checkouts covers the
        # early invocation; a different verification script does not
        wf(
            repo,
            "nested.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Read the source lock
                    run: node tools/check-upstream-lock.mjs --ci
                  - name: Check out the nested package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      path: packages/a
                  - name: Verify something else
                    run: node tools/verify-source-lock.mjs
            """,
        )
        result = github_actions.check(repo, cfg(gh_nested_lock_scripts=("verify-source-lock.mjs",)))
        assert not result
        finding = next(f for f in result.findings if "check-upstream-lock.mjs" in f)
        assert "step 1" in finding
        assert "before the nested source checkouts" in finding

    def test_same_script_rerun_after_checkouts_covers(self, repo: Path):
        wf(
            repo,
            "nested.yml",
            """
            jobs:
              verify:
                steps:
                  - name: Read the source lock
                    run: node tools/check-upstream-lock.mjs --ci
                  - name: Check out the nested package
                    uses: actions/checkout@v7
                    with:
                      repository: example/lib-a
                      path: packages/a
                  - name: Read the source lock again
                    run: node tools/check-upstream-lock.mjs --ci
            """,
        )
        assert github_actions.check(repo, cfg()).ok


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

    def test_frozen_install_of_manifest_private_dependency_reported(self, repo: Path):
        # The real consumer shape: the dependency text lives in the manifest
        # and lockfile, and the step is a bare frozen install.
        manifest(
            repo,
            "package.json",
            """
            {
              "name": "myrepo",
              "dependencies": { "shopfront-ui": "github:example/shopfront-ui" }
            }
            """,
        )
        manifest(
            repo,
            "pnpm-lock.yaml",
            """
            packages:
              shopfront-ui:
                resolution: {tarball: https://codeload.github.com/example/shopfront-ui/tar.gz/00112233445566778899aabbccddeeff00112233}
            """,
        )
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
        result = github_actions.check(repo, cfg(gh_private_repos=("example/shopfront-ui",)))
        assert not result
        finding = next(f for f in result.findings if "example/shopfront-ui" in f)
        assert "no visible authentication" in finding
        assert ".github/workflows/deps.yml" in finding
        assert "step 2" in finding
        assert "Install the locked workspace" in finding
        assert any(name in finding for name in ("package.json", "pnpm-lock.yaml"))

    def test_authenticated_frozen_install_of_manifest_private_dependency_ok(self, repo: Path):
        manifest(
            repo,
            "package.json",
            """
            {
              "name": "myrepo",
              "dependencies": { "shopfront-ui": "github:example/shopfront-ui" }
            }
            """,
        )
        manifest(
            repo,
            "pnpm-lock.yaml",
            """
            packages:
              shopfront-ui:
                resolution: {tarball: https://codeload.github.com/example/shopfront-ui/tar.gz/00112233445566778899aabbccddeeff00112233}
            """,
        )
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
                    run: pnpm install --frozen-lockfile
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/shopfront-ui",))).ok

    def test_frozen_install_with_same_step_insteadof_auth_ok(self, repo: Path):
        manifest(
            repo,
            "package.json",
            """
            {
              "name": "myrepo",
              "dependencies": { "shopfront-ui": "github:example/shopfront-ui" }
            }
            """,
        )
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
                      pnpm install --frozen-lockfile
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/shopfront-ui",))).ok

    def test_non_install_git_fetch_step_is_not_an_install_ok(self, repo: Path):
        # real consumer shape: a revision-verification step runs git fetch
        # against checked-out packages and a lock script, then rewrites the
        # remote URLs to plain https://github.com/... — none of that installs
        # anything even though the repo's lockfile declares private git deps;
        # the fetches authenticate through the checkouts' persisted tokens
        manifest(
            repo,
            "pnpm-lock.yaml",
            """
            packages:
              lib-a:
                specifier: github:example/lib-a#abc123
                version: git+https://github.com/example/lib-a.git#abc123
            """,
        )
        wf(
            repo,
            "verify.yml",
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
                  - name: Verify exact package revisions
                    run: |
                      set -eu
                      git -C packages/a fetch --no-tags origin "refs/tags/abc123:refs/tags/abc123"
                      node tools/check-upstream-lock.mjs --ci
                      git -C packages/a remote set-url origin https://github.com/example/lib-a
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok

    def test_nested_registry_only_npm_ci_scoped_to_its_own_manifests(self, repo: Path):
        # the real subproject shape: a nested package installs with its own
        # working-directory and its own lockfile; the root's private git deps
        # accuse the root install only, never the subproject's registry-only
        # install
        manifest(
            repo,
            "package.json",
            """
            {
              "name": "myrepo",
              "dependencies": { "lib-a": "github:example/lib-a" }
            }
            """,
        )
        manifest(
            repo,
            "pnpm-lock.yaml",
            """
            packages:
              lib-a:
                specifier: github:example/lib-a#abc123
                version: git+https://github.com/example/lib-a.git#abc123
            """,
        )
        manifest(
            repo,
            "email/package-lock.json",
            """
            {
              "name": "subproject",
              "lockfileVersion": 3,
              "packages": {
                "node_modules/react": {
                  "resolved": "https://registry.npmjs.org/react/-/react-19.0.0.tgz",
                  "integrity": "sha512-registryonly="
                }
              }
            }
            """,
        )
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install dependencies
                    run: pnpm install --frozen-lockfile
                  - name: Install the subproject dependencies
                    working-directory: email
                    run: npm ci
            """,
        )
        result = github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",)))
        assert not result  # the ROOT install is red without auth
        assert any("Install dependencies" in f for f in result.findings)
        assert not any("Install the subproject dependencies" in f for f in result.findings)

    def test_nested_install_of_its_own_private_dependency_reported(self, repo: Path):
        # a subproject that declares its OWN private git dep is caught from
        # its own lockfile, with that lockfile named
        manifest(
            repo,
            "email/package-lock.json",
            """
            {
              "name": "subproject",
              "lockfileVersion": 3,
              "packages": {
                "node_modules/lib-a": {
                  "version": "git+ssh://git@github.com/example/lib-a.git#abc123"
                }
              }
            }
            """,
        )
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the subproject dependencies
                    working-directory: email
                    run: npm ci
            """,
        )
        result = github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",)))
        assert not result
        finding = next(f for f in result.findings if "example/lib-a" in f)
        assert "no visible authentication" in finding
        assert "step 2" in finding
        assert "Install the subproject dependencies" in finding
        assert "email/package-lock.json" in finding

    def test_job_level_working_directory_scopes_manifests(self, repo: Path):
        # the job's defaults.run.working-directory scopes the install's
        # manifest scan exactly like a step-level working-directory
        manifest(
            repo,
            "package.json",
            """
            {
              "name": "myrepo",
              "dependencies": { "lib-a": "github:example/lib-a" }
            }
            """,
        )
        manifest(
            repo,
            "email/package-lock.json",
            """
            {
              "name": "subproject",
              "lockfileVersion": 3,
              "packages": {
                "node_modules/react": {
                  "resolved": "https://registry.npmjs.org/react/-/react-19.0.0.tgz",
                  "integrity": "sha512-registryonly="
                }
              }
            }
            """,
        )
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                defaults:
                  run:
                    working-directory: email
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the subproject dependencies
                    run: npm ci
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok

    def test_registry_only_private_named_package_not_reported(self, repo: Path):
        # A registry package whose NAME maps to a private repo slug is not a
        # GitHub source dependency: only a GitHub source form accuses.
        manifest(
            repo,
            "package.json",
            """
            {
              "name": "myrepo",
              "dependencies": { "@example/lib-a": "^1.2.3" }
            }
            """,
        )
        manifest(
            repo,
            "pnpm-lock.yaml",
            """
            packages:
              "@example/lib-a@1.2.3":
                resolution: {integrity: sha512-registryonly=}
            """,
        )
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
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok

    def test_manifest_declared_public_dependency_ok(self, repo: Path):
        manifest(
            repo,
            "package.json",
            """
            {
              "name": "myrepo",
              "dependencies": { "lib-a": "github:example/lib-a" }
            }
            """,
        )
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the locked workspace
                    run: npm ci
            """,
        )
        assert github_actions.check(repo, cfg(gh_public_repos=("example/lib-a",))).ok

    def test_python_manifest_private_dependency_reported(self, repo: Path):
        manifest(
            repo,
            "pyproject.toml",
            """
            [project]
            name = "myrepo"
            version = "0.1.0"
            dependencies = ["lib-a @ git+https://github.com/example/lib-a.git"]
            """,
        )
        manifest(
            repo,
            "uv.lock",
            """
            [[package]]
            name = "lib-a"
            source = { git = "https://github.com/example/lib-a" }
            """,
        )
        wf(
            repo,
            "deps.yml",
            """
            jobs:
              install:
                steps:
                  - uses: actions/checkout@v7
                  - name: Sync the locked environment
                    run: uv sync --frozen
            """,
        )
        result = github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",)))
        assert not result
        finding = next(f for f in result.findings if "example/lib-a" in f)
        assert "no visible authentication" in finding
        assert ".github/workflows/deps.yml" in finding
        assert "step 2" in finding
        assert "Sync the locked environment" in finding
        assert "uv.lock" in finding

    def test_authenticated_python_install_ok(self, repo: Path):
        manifest(
            repo,
            "pyproject.toml",
            """
            [project]
            name = "myrepo"
            version = "0.1.0"
            dependencies = ["lib-a @ git+https://github.com/example/lib-a.git"]
            """,
        )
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
                  - name: Sync the locked environment
                    run: uv sync --frozen
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok


class TestManifestToolScoping:
    """A package-manager install inspects only its own ecosystem's
    manifests/lockfiles: pip/uv/poetry -> pyproject/uv.lock/requirements*,
    pnpm -> package.json/pnpm-lock*, npm -> package.json/package-lock.json,
    yarn -> package.json/yarn.lock. A Python install must never be accused by
    pnpm-lock.yaml, and a node install never by uv.lock."""

    def test_python_install_ignores_node_lockfiles_ok(self, repo: Path):
        # real consumer shape: `python3 -m pip install --quiet pyyaml` in a
        # repo whose pnpm-lock.yaml declares private git deps — those deps are
        # not what pip installs
        manifest(
            repo,
            "pnpm-lock.yaml",
            """
            packages:
              lib-a:
                specifier: github:example/lib-a#abc123
                version: git+https://github.com/example/lib-a.git#abc123
            """,
        )
        wf(
            repo,
            "ci.yml",
            """
            jobs:
              verify:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the guard runtime
                    run: python3 -m pip install --quiet pyyaml
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok

    def test_node_install_ignores_python_lockfiles_ok(self, repo: Path):
        manifest(
            repo,
            "uv.lock",
            """
            [[package]]
            name = "lib-a"
            source = { git = "https://github.com/example/lib-a" }
            """,
        )
        wf(
            repo,
            "ci.yml",
            """
            jobs:
              verify:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the locked workspace
                    run: pnpm install --frozen-lockfile
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok

    def test_python_install_without_github_deps_ok(self, repo: Path):
        # the guard's own CI shape: Python installs with no GitHub deps in the
        # python manifests must stay green
        manifest(
            repo,
            "pyproject.toml",
            """
            [project]
            name = "myrepo"
            version = "0.1.0"
            dependencies = ["pyyaml>=6.0"]
            """,
        )
        manifest(
            repo,
            "uv.lock",
            """
            [[package]]
            name = "pyyaml"
            version = "6.0.1"
            source = { registry = "https://pypi.org/simple" }
            """,
        )
        wf(
            repo,
            "ci.yml",
            """
            jobs:
              verify:
                steps:
                  - uses: actions/checkout@v4
                  - name: Install the guard runtime
                    run: python3 -m pip install --quiet pyyaml
                  - name: Install
                    run: uv sync --group dev
            """,
        )
        assert github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",))).ok

    def test_python_install_of_requirements_private_dependency_reported(self, repo: Path):
        # the matching python manifests still accuse: a requirements file is
        # exactly what `pip install -r` reads
        manifest(
            repo,
            "requirements.txt",
            """
            lib-a @ git+https://github.com/example/lib-a.git
            """,
        )
        wf(
            repo,
            "ci.yml",
            """
            jobs:
              verify:
                steps:
                  - uses: actions/checkout@v7
                  - name: Install the pinned tools
                    run: python3 -m pip install -r requirements.txt
            """,
        )
        result = github_actions.check(repo, cfg(gh_private_repos=("example/lib-a",)))
        assert not result
        finding = next(f for f in result.findings if "example/lib-a" in f)
        assert "no visible authentication" in finding
        assert "step 2" in finding
        assert "Install the pinned tools" in finding
        assert "requirements.txt" in finding


class TestTagVerification:
    """A tag verified in a step must be fetched by checkout or by an explicit
    tag fetch in the job."""

    def test_checkout_with_static_tag_ref_ok(self, repo: Path):
        # actions/checkout with ref: v1.2.3 fetches that tag even at the
        # default fetch-depth: a later verification of it is green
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
        assert github_actions.check(repo, cfg()).ok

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
                      ref: refs/heads/main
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


class TestPlaywrightRunnerCompatibility:
    """A pinned Playwright older than its runner image's official browser
    support cannot install browsers there (the real kb-linktree failure:
    @playwright/test 1.58.2 when ubuntu-latest resolved to the ubuntu-26.04
    image; Playwright supports 26.04 only from 1.61.0). Only a PROVEN pair
    accuses: an explicit ubuntu-<ver> runs-on and one exact X.Y.Z pin."""

    def test_pinned_playwright_on_ubuntu_26_04_reported(self, repo: Path):
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-26.04
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Install Playwright Chromium
                    run: pnpm exec playwright install --with-deps chromium
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        assert len(result.findings) == 1
        finding = result.findings[0]
        assert "Playwright 1.58.2 cannot install browsers on ubuntu-26.04" in finding
        assert "1.61.0" in finding
        assert ".github/workflows/check.yml" in finding
        assert "job 'check'" in finding
        assert "step 2" in finding
        assert "Install Playwright Chromium" in finding

    def test_same_pin_on_ubuntu_24_04_is_green(self, repo: Path):
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-24.04
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Install Playwright Chromium
                    run: pnpm exec playwright install --with-deps chromium
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_newer_pin_on_ubuntu_26_04_is_green(self, repo: Path):
        # Ubuntu 26.04 is NOT inherently broken: a Playwright that
        # officially supports it installs browsers there.
        manifest(repo, "package.json", '{"devDependencies": {"@playwright/test": "1.62.0"}}')
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-26.04
                steps:
                  - name: Install Playwright Chromium
                    run: pnpm exec playwright install --with-deps chromium
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_dynamic_runner_is_never_a_proven_failure(self, repo: Path):
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ${{ matrix.os }}
                strategy:
                  matrix:
                    os: [ubuntu-26.04]
                steps:
                  - name: Install Playwright Chromium
                    run: pnpm exec playwright install --with-deps chromium
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_steps_without_browser_installs_are_green(self, repo: Path):
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-26.04
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Install dependencies
                    run: pnpm install --frozen-lockfile
                  - name: Browser tests
                    run: pnpm exec playwright test --ignore-snapshots
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_install_deps_is_not_a_download(self, repo: Path):
        # `playwright install-deps` installs system libraries only and
        # downloads no browser: nothing to prove about a download.
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-26.04
                steps:
                  - name: Install system libraries
                    run: pnpm exec playwright install-deps chromium
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_range_pin_is_not_a_proven_version(self, repo: Path):
        manifest(repo, "package.json", '{"devDependencies": {"@playwright/test": "^1.58.2"}}')
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-26.04
                steps:
                  - name: Install Playwright Chromium
                    run: pnpm exec playwright install --with-deps chromium
            """,
        )
        assert github_actions.check(repo, cfg()).ok


class TestPlaywrightBrowserReuse:
    """A Chromium download while a usable browser is already provisioned
    (the job supplies PLAYWRIGHT_EXECUTABLE_PATH, or a
    `gh_existing_browser_paths` entry exists on this machine) re-downloads
    what is installed. A step that explicitly downloads a different
    runtime needs its own download, and nothing provisioned means
    nothing to reuse."""

    def test_configured_browser_with_unnecessary_download_reported(self, repo: Path):
        browser = fake_browser(repo)
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-24.04
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Install Playwright Chromium
                    run: pnpm exec playwright install --with-deps chromium
            """,
        )
        result = github_actions.check(repo, cfg(gh_existing_browser_paths=(browser,)))
        assert not result
        finding = next(f for f in result.findings if "gh_existing_browser_paths" in f)
        assert browser in finding
        assert "PLAYWRIGHT_EXECUTABLE_PATH" in finding
        assert ".github/workflows/check.yml" in finding
        assert "step 2" in finding
        assert "Install Playwright Chromium" in finding

    def test_supplied_executable_path_with_download_reported(self, repo: Path):
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-24.04
                env:
                  PLAYWRIGHT_EXECUTABLE_PATH: /opt/provisioned/chrome
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Install Playwright Chromium
                    run: pnpm exec playwright install --with-deps chromium
            """,
        )
        result = github_actions.check(repo, cfg())
        assert not result
        finding = next(f for f in result.findings if "reuse the installed browser" in f)
        assert "/opt/provisioned/chrome" in finding
        assert "step 2" in finding

    def test_existing_browser_with_executable_path_and_no_download_is_green(self, repo: Path):
        browser = fake_browser(repo)
        wf(
            repo,
            "check.yml",
            f"""
            jobs:
              check:
                runs-on: ubuntu-24.04
                env:
                  PLAYWRIGHT_EXECUTABLE_PATH: {browser}
                steps:
                  - name: Check out
                    uses: actions/checkout@v7
                  - name: Typecheck, test and build
                    run: pnpm check
            """,
        )
        assert github_actions.check(repo, cfg(gh_existing_browser_paths=(browser,))).ok

    def test_no_provisioned_browser_allows_the_download(self, repo: Path):
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-latest
                steps:
                  - name: Install Playwright Chromium
                    run: npx playwright install --with-deps chromium
            """,
        )
        assert github_actions.check(repo, cfg()).ok

    def test_configured_path_that_does_not_exist_allows_the_download(self, repo: Path):
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-24.04
                steps:
                  - name: Install Playwright Chromium
                    run: pnpm exec playwright install --with-deps chromium
            """,
        )
        missing = str(repo / "missing-chrome")
        assert github_actions.check(repo, cfg(gh_existing_browser_paths=(missing,))).ok

    def test_different_runtime_download_is_allowed(self, repo: Path):
        browser = fake_browser(repo)
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-24.04
                steps:
                  - name: Install Playwright WebKit
                    run: pnpm exec playwright install --with-deps webkit
            """,
        )
        assert github_actions.check(repo, cfg(gh_existing_browser_paths=(browser,))).ok

    def test_existing_browser_unsupported_runner_still_reports_compatibility(self, repo: Path):
        browser = fake_browser(repo)
        manifest(repo, "package.json", PLAYWRIGHT_PIN)
        wf(
            repo,
            "check.yml",
            """
            jobs:
              check:
                runs-on: ubuntu-26.04
                steps:
                  - name: Install Playwright WebKit
                    run: pnpm exec playwright install --with-deps webkit
            """,
        )
        result = github_actions.check(repo, cfg(gh_existing_browser_paths=(browser,)))
        assert not result
        finding = next(f for f in result.findings if "cannot install browsers on ubuntu-26.04" in f)
        assert "1.58.2" in finding
        assert "step 1" in finding
        assert not any("reuse the installed browser" in f or "gh_existing_browser_paths" in f for f in result.findings)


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
