"""The github-actions gate: static workflow checks before push/release.

Parses .github/workflows/*.yml|*.yaml structurally (PyYAML) and refuses
the predictable workflow failures that GitHub Actions would otherwise
only show at run time:

- nested source verification (a lock/verification command that inspects
  nested checkouts) that never runs after those checkouts exist
- tag verification without a tag fetch
- git fetch/push against a package checked out with
  persist-credentials: false after the stored credentials are removed
- private git dependency installation without visible authentication

BOUNDARY: a static guard is not a substitute for a real green GitHub
Actions run. Green here means the workflow is coherent on paper; only a
live run proves it executes. Every finding names the workflow path and
the step (index and name).

Visibility and shape are CONFIG, never guesswork: `gh_private_repos` /
`gh_public_repos` declare what a short dependency spec names, and a
github.com URL is a git dependency by construction. `gh_nested_lock_scripts`
adds recognized nested-source verification command names on top of the
generic `check-upstream-lock` shape.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from .config import CheckResult, Config

TAG = re.compile(r"(?<![\w./-])v?\d+\.\d+\.\d+(?![\w./-])")
GIT_URL_DEP = re.compile(
    r"(?:git\+)?(?:https?://|ssh://git@|git@)github\.com[/:]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?(?![\w.-])"
)
SHORT_DEP = re.compile(r"(?:^|[\s'\"=])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?=[\s'\"]|$)")
GIT_C_OP = re.compile(r"git\s+-C\s+(\S+)\s+(fetch|push)\b")
GIT_CD_OP = re.compile(r"\bcd\s+(\S+)\s*(?:&&|;)")
GIT_OP = re.compile(r"(?<![\w-])git\s+(fetch|push)\b")
TAG_FETCH = re.compile(r"git\s+fetch\b[^\n]*\s--tags\b")
TAG_REF = re.compile(r"refs/tags/([^\s:'\"]+)")
VERIFY_MARKER = re.compile(r"verify-tag|check-tag|verify-release|check-upstream-lock|rev-parse|cat-file")
DEFAULT_LOCK_SCRIPT = re.compile(r"check-upstream-lock(?:\.[A-Za-z0-9]+)?")
CHECKOUT = re.compile(r"(?:^|/)checkout@", re.I)
INSTALL_TOOL = re.compile(
    r"\b(pnpm|npm|yarn|uv|pip3?(?:\.\d+)*|poetry)\s+(?:-\S+\s+)*(?:install|i|ci|add|sync)\b", re.I
)
GITHUB_SOURCE = re.compile(
    r"(?:git\+)?(?:https?://(?:codeload\.)?|ssh://git@|git@)github\.com[/:]"
    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?(?![\w.-])"
    r"|github:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
)
PYTHON_MANIFESTS = ("pyproject.toml", "uv.lock", "poetry.lock", "requirements.txt", "requirements-dev.txt")
# Each package manager inspects ONLY its own ecosystem's manifests/lockfiles:
# a pip/uv/poetry install is never accused by pnpm-lock.yaml, and a node
# install never by uv.lock.
TOOL_MANIFESTS: dict[str, tuple[str, ...]] = {
    "pnpm": ("package.json", "pnpm-lock.yaml", "pnpm-lock.yml"),
    "npm": ("package.json", "package-lock.json"),
    "yarn": ("package.json", "yarn.lock"),
    "uv": PYTHON_MANIFESTS,
    "pip": PYTHON_MANIFESTS,
    "poetry": PYTHON_MANIFESTS,
}
# Real `playwright install` browser downloads (`install-deps` installs
# system libraries only and downloads nothing).
PLAYWRIGHT_INSTALL = re.compile(r"(?<![\w-])playwright\s+install(?!-)\b", re.I)
PLAYWRIGHT_TARGET = re.compile(r"playwright\s+install\S*\s+(?:--\S+\s+)*(\S+)", re.I)
RUNS_ON_UBUNTU = re.compile(r"^ubuntu-(\d+\.\d+)$")
NODE_PIN = re.compile(r'"(?:@playwright/test|playwright)"\s*:\s*"(\d+\.\d+\.\d+)"')
ENV_SET = re.compile(r"^\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)=", re.M)
# The exact Playwright release that added ubuntu-26.04 support.
PLAYWRIGHT_UBUNTU_26_MIN = (1, 61, 0)


def _is_setup_line(line: str) -> bool:
    """A line that configures git/credential authentication (not its removal)."""
    lowered = line.lower()
    if "--unset" in line or "--remove-section" in line:
        return False
    return any(marker in lowered for marker in ("insteadof", "extraheader", "gh auth setup-git", ".netrc"))


def _is_removal_line(line: str) -> bool:
    """A line that removes a previously configured credential (an insteadOf
    rewrite torn down with --unset / --remove-section)."""
    return "insteadof" in line.lower() and ("--unset" in line or "--remove-section" in line)


def _run_lines(step: dict) -> list[str]:
    run = step.get("run")
    return run.splitlines() if isinstance(run, str) else []


def _step_name(step: dict) -> str:
    name = step.get("name")
    return str(name) if name else "(unnamed)"


def _run_text(step: dict) -> str:
    run = step.get("run")
    return run if isinstance(run, str) else ""


def _with(step: dict) -> dict:
    with_ = step.get("with")
    return with_ if isinstance(with_, dict) else {}


def _label(rel: str, job: str, index: int, step: dict) -> str:
    return f"{rel}: job '{job}' step {index} '{_step_name(step)}'"


def _is_checkout(step: dict) -> bool:
    uses = step.get("uses")
    return isinstance(uses, str) and bool(CHECKOUT.search(uses))


def _is_nested_checkout(step: dict) -> bool:
    """A checkout of ANOTHER repository (named or placed in its own path):
    the nested sources a lock/verification command inspects."""
    if not _is_checkout(step):
        return False
    with_ = _with(step)
    return bool(with_.get("repository") or with_.get("path"))


def _norm_path(raw: str) -> str:
    return raw.strip().removeprefix("./").strip("/") or "."


def _git_ops(text: str) -> list[tuple[str, str]]:
    """Git fetch/push operations with the path they target: `git -C <dir>`,
    `cd <dir> &&` (which moves the rest of the line), and the plain form
    against the current path (`.` at line start). Nothing broader."""
    out: list[tuple[str, str]] = []
    for line in text.splitlines():
        cwd = "."
        marks = sorted(
            ((m.start(), m) for m in (*GIT_CD_OP.finditer(line), *GIT_C_OP.finditer(line), *GIT_OP.finditer(line))),
            key=lambda pair: pair[0],
        )
        for _, match in marks:
            if match.re is GIT_CD_OP:
                cwd = _norm_path(match.group(1))
            elif match.re is GIT_C_OP:
                out.append((_norm_path(match.group(1)), match.group(2)))
            else:
                out.append((cwd, match.group(1)))
    return out


def _checkout_path(step: dict) -> str:
    """The path a checkout materializes: `path` or the default workspace `.`."""
    return _norm_path(str(_with(step).get("path") or ""))


def _is_deauthing_checkout(step: dict) -> bool:
    """A checkout that stores NO credential: `persist-credentials: false`
    tears down whatever token the step used (an explicit `token` input OR the
    default `github.token`), so from this step onward a git fetch/push against
    its path cannot authenticate. No separate cleanup step is required."""
    if not _is_checkout(step):
        return False
    persisted = _with(step).get("persist-credentials")
    return persisted in (False, "false", "False")


def _visible_auth(step: dict) -> bool:
    """Credential setup visible to a DIFFERENT repository's clone: the
    insteadOf/extraheader/netrc/`gh auth setup-git` configuration an installer
    needs to fetch a private git dependency. A checkout does NOT count here:
    its persisted token (explicit or the default github.token) is stored in
    the checked-out repo's own git config and authenticates only fetch/push of
    that path — which `_check_credentials` models — not the external clones a
    dependency installer makes. That is why a plain `pnpm install` of a
    private git dependency fails anonymously even after a normal checkout."""
    return any(_is_setup_line(line) for line in _run_lines(step))


def _lock_script(text: str, cfg: Config) -> str | None:
    match = DEFAULT_LOCK_SCRIPT.search(text)
    if match:
        return match.group(0)
    for script in cfg.gh_nested_lock_scripts:
        if script and script in text:
            return script
    return None


def _pin_tuple(pin: str) -> tuple[int, int, int] | None:
    return tuple(int(part) for part in pin.split("."))  # type: ignore[return-value]


def _playwright_pin(repo: Path, step: dict, job_workdir: str) -> str | None:
    """The exact X.Y.Z Playwright pin the install step's manifests declare,
    or None when a range/wildcard/absent pin leaves the version unproven.
    Reads `@playwright/test` / `playwright` from the same scoped package.json
    the install step would resolve."""
    workdir = _step_workdir(step, job_workdir)
    path = repo / workdir / "package.json" if workdir else repo / "package.json"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    pins = NODE_PIN.findall(text)
    return pins[0] if pins else None


def _playwright_downloads(step: dict) -> list[str]:
    """The browser runtimes a `playwright install` step downloads: the named
    targets, or all configured runtimes when none are named."""
    out: list[str] = []
    for line in _run_lines(step):
        match = PLAYWRIGHT_TARGET.search(line)
        if not match or not PLAYWRIGHT_INSTALL.search(line):
            continue
        arg = match.group(1)
        if arg.startswith("-") or "${{" in arg:
            out.append("*")
        else:
            out.append(arg.lower())
    return out


def _check_playwright_compatibility(
    rel: str,
    job: str,
    job_def: dict,
    steps: list[tuple[int, dict]],
    cfg: Config,
    repo: Path,
    job_workdir: str,
    findings: list[str],
) -> set[int]:
    """A pinned Playwright older than its runner image's official browser
    support cannot install browsers there (the real kb-linktree failure:
    @playwright/test 1.58.2 when ubuntu-latest resolved to the ubuntu-26.04
    image). Only a PROVEN pair accuses: an explicit `ubuntu-<ver>` runs-on
    and one exact X.Y.Z pin in the step's own package.json. A dynamic runs-on
    or a range/unknown version is not proven and stays green. Returns the
    flagged step indexes: when the runtime cannot install there, that is the
    only finding worth reporting for the step."""
    flagged: set[int] = set()
    runs_on = job_def.get("runs-on")
    image = str(runs_on) if isinstance(runs_on, (str, int, float)) else ""
    image_match = RUNS_ON_UBUNTU.match(image)
    if not image_match or image_match.group(1) != "26.04":
        return flagged
    for index, step in steps:
        if not _playwright_downloads(step):
            continue
        pin = _playwright_pin(repo, step, job_workdir)
        if pin is None:
            continue
        pinned = _pin_tuple(pin)
        if pinned is None or pinned >= PLAYWRIGHT_UBUNTU_26_MIN:
            continue
        flagged.add(index)
        findings.append(
            f"{_label(rel, job, index, step)}: Playwright {pin} cannot install browsers on ubuntu-26.04 "
            "(the first release supporting that image is 1.61.0; upgrade the pin or pin the runner to ubuntu-24.04)"
        )
    return flagged


def _check_playwright_browser_reuse(
    rel: str,
    job: str,
    job_def: dict,
    steps: list[tuple[int, dict]],
    cfg: Config,
    compat_flagged: set[int],
    findings: list[str],
) -> None:
    """A browser download while a usable browser is already provisioned
    re-downloads what is installed. Two provisions count: the job supplies
    `PLAYWRIGHT_EXECUTABLE_PATH` (job env, or set earlier in the job's run
    steps), or a `gh_existing_browser_paths` entry exists on the checking
    machine. Only a download of the provisioned runtime family (chromium,
    or all runtimes when the install names none) accuses: a step that
    downloads a different runtime needs its own download, and nothing
    provisioned means nothing to reuse. When the runtime cannot install on
    the runner at all, the compatibility finding is the only one reported."""
    configured = [path for path in cfg.gh_existing_browser_paths if Path(path).exists()]
    job_env = job_def.get("env")
    exec_paths: list[str] = []
    if isinstance(job_env, dict) and job_env.get("PLAYWRIGHT_EXECUTABLE_PATH"):
        exec_paths.append(str(job_env["PLAYWRIGHT_EXECUTABLE_PATH"]))
    for _, step in steps:
        for match in ENV_SET.finditer(_run_text(step)):
            if match.group(1) == "PLAYWRIGHT_EXECUTABLE_PATH":
                value = _run_text(step)[match.end() :].splitlines()[0].strip().strip("'\"")
                if value:
                    exec_paths.append(value)
    for index, step in steps:
        targets = _playwright_downloads(step)
        provisioned = bool(configured or exec_paths)
        if not targets or not provisioned or index in compat_flagged:
            continue
        if not all(target in ("*", "chromium") for target in targets):
            continue
        shown = " or ".join(f"`{path}`" for path in (exec_paths or configured))
        findings.append(
            f"{_label(rel, job, index, step)}: downloads Playwright browsers although a browser is already "
            f"provisioned ({shown}); reuse the installed browser via PLAYWRIGHT_EXECUTABLE_PATH instead of "
            "downloading again (gh_existing_browser_paths declares locally provisioned browsers)"
        )


def _check_step_shape(repo: Path, rel: str, job: str, index: int, step: dict, findings: list[str]) -> None:
    label = _label(rel, job, index, step)
    run = step.get("run")
    if run is not None and not isinstance(run, str):
        findings.append(f"{label}: `run` must be a string, got {type(run).__name__}")
        return
    uses = step.get("uses")
    if not isinstance(uses, str):
        return
    if uses.startswith("./"):
        root = repo / uses[2:]
        if not any((root / name).is_file() for name in ("action.yml", "action.yaml", "Dockerfile")):
            findings.append(f"{label}: local action {uses} not found")
    elif "@" not in uses and not uses.startswith("docker://"):
        findings.append(f"{label}: unpinned `uses` '{uses}' (pin it to a tag or SHA)")


def _check_nested_verification(
    rel: str, job: str, steps: list[tuple[int, dict]], cfg: Config, findings: list[str]
) -> None:
    """A lock/verification command inspects the nested sources: it must run
    AFTER the nested checkouts exist. An invocation that only runs before
    them verifies nothing (or fails outright)."""
    nested = [index for index, step in steps if _is_nested_checkout(step)]
    if not nested:
        return
    for index, step in steps:
        script = _lock_script(_run_text(step), cfg)
        if script is None:
            continue
        later_checkouts = [other for other in nested if other > index]
        covered = any(_lock_script(_run_text(s), cfg) == script for other, s in steps if other > max(nested))
        if later_checkouts and not covered:
            first = min(later_checkouts)
            first_step = dict(steps)[first]
            findings.append(
                f"{_label(rel, job, index, step)}: verifies nested sources via `{script}` "
                f"before the nested source checkouts (first is step {first} '{_step_name(first_step)}') "
                "and never after them"
            )


def _check_credentials(rel: str, job: str, steps: list[tuple[int, dict]], findings: list[str]) -> None:
    """A checkout with persist-credentials: false leaves its path (default
    `.`) without a stored credential: a git fetch/push against that path from
    that step onward cannot authenticate. The deauth is the checkout itself,
    with or without an explicit token input and with no separate cleanup
    step; an explicit insteadOf cleanup is preserved as named evidence."""
    deauthed: list[tuple[int, dict, str]] = []
    cleanups: list[tuple[int, dict]] = []
    for index, step in steps:
        if _is_deauthing_checkout(step):
            deauthed.append((index, step, _checkout_path(step)))
        if any(_is_removal_line(line) for line in _run_lines(step)):
            cleanups.append((index, step))
    if not deauthed:
        return
    for index, step in steps:
        for target, op in _git_ops(_run_text(step)):
            causes = [
                (i, s)
                for i, s, path in deauthed
                if path == target
                and i < index
                and not any(
                    _is_setup_line(line) for later, mid in steps if i < later < index for line in _run_lines(mid)
                )
            ]
            if not causes:
                continue
            parts = [f"persist-credentials: false at step {i} '{_step_name(s)}'" for i, s in causes]
            parts.extend(
                f"explicit cleanup at step {j} '{_step_name(s)}'" for j, s in cleanups if j < index
            )
            findings.append(
                f"{_label(rel, job, index, step)}: git {op} against {target} after its credentials were removed "
                f"({'; '.join(parts)})"
            )


def _manifest_git_deps(root: Path, files: tuple[str, ...], prefix: str = "") -> dict[str, tuple[str, ...]]:
    """Declared slugs mapped to the given manifests/lockfiles under `root`
    that reference them through an explicit GitHub SOURCE form (git URL,
    codeload tarball, `github:` shorthand). A registry version string is
    never a GitHub source dependency, however the package is named. `prefix`
    makes the named files repo-relative (`email/package-lock.json`)."""
    out: dict[str, list[str]] = {}
    for name in files:
        path = root / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        shown = f"{prefix}/{name}" if prefix else name
        for match in GITHUB_SOURCE.finditer(text):
            slug = match.group(1) or match.group(2)
            names = out.setdefault(slug, [])
            if shown not in names:
                names.append(shown)
    return {slug: tuple(names) for slug, names in out.items()}


def _norm_workdir(raw: str) -> str:
    return raw.strip().replace("\\", "/").removeprefix("./").strip("/")


def _job_workdir(job: dict) -> str:
    """The job's `defaults.run.working-directory`: the baseline its steps
    run in unless a step names its own."""
    defaults = job.get("defaults")
    if not isinstance(defaults, dict):
        return ""
    run_defaults = defaults.get("run")
    if not isinstance(run_defaults, dict):
        return ""
    return _norm_workdir(str(run_defaults.get("working-directory") or ""))


def _step_workdir(step: dict, job_workdir: str) -> str:
    """The directory a step's command runs in: its own `working-directory`,
    else the job default, else the repo root."""
    wd = step.get("working-directory")
    if isinstance(wd, str) and wd.strip():
        return _norm_workdir(wd)
    return job_workdir


def _scoped_manifest_deps(
    repo: Path, step: dict, job_workdir: str, tool: str, cache: dict[tuple[str, str], dict[str, tuple[str, ...]]]
) -> dict[str, tuple[str, ...]]:
    """The manifests this install step actually reads: its own ecosystem's
    files in its own directory, never the repo root's when the step runs
    elsewhere and never another ecosystem's lockfiles. One scan per
    (directory, tool) per check."""
    workdir = _step_workdir(step, job_workdir)
    key = (workdir, tool)
    if key not in cache:
        root = repo / workdir if workdir else repo
        if workdir and not root.resolve().is_relative_to(repo.resolve()):
            cache[key] = {}
        else:
            cache[key] = _manifest_git_deps(root, TOOL_MANIFESTS[tool], workdir)
    return cache[key]


def _check_installs(
    rel: str,
    job: str,
    steps: list[tuple[int, dict]],
    cfg: Config,
    repo: Path,
    job_workdir: str,
    manifest_cache: dict[tuple[str, str], dict[str, tuple[str, ...]]],
    findings: list[str],
) -> None:
    """A git dependency needs visible authentication in the same step or an
    earlier visible credential configuration. Only a package-manager install
    command installs anything: a `git fetch` / lock-script / remote-URL step
    in a repo whose manifests declare git deps is not an install, whatever
    URLs its commands mention. Each tool inspects only its OWN ecosystem's
    manifests in the step's directory (its `working-directory`, else the
    job's `defaults.run.working-directory`, else the repo root): pip/uv/
    poetry -> pyproject/uv.lock/poetry.lock/requirements*, pnpm -> package.json/
    pnpm-lock*, npm -> package.json/package-lock.json, yarn -> package.json/
    yarn.lock. Visibility is declared config: `gh_public_repos` exempts,
    `gh_private_repos` accuses, and an explicit github.com git URL in the
    install command is a git dependency regardless (its visibility is simply
    undeclared)."""
    public = set(cfg.gh_public_repos)
    private = set(cfg.gh_private_repos)
    for index, step in steps:
        text = _run_text(step)
        tool_match = INSTALL_TOOL.search(text) if text else None
        if not tool_match:
            continue
        tool = tool_match.group(1).lower()
        if tool.startswith("pip"):
            tool = "pip"
        explicit = {match.group(1) for match in GIT_URL_DEP.finditer(text)}
        wanted: dict[str, list[str]] = {}
        for slug in explicit | {match.group(1) for match in SHORT_DEP.finditer(text)}:
            if slug in public or (slug not in private and slug not in explicit):
                continue
            wanted.setdefault(slug, [])
        for slug, names in _scoped_manifest_deps(repo, step, job_workdir, tool, manifest_cache).items():
            if slug in private and slug not in public:
                wanted.setdefault(slug, []).extend(names)
        for slug in sorted(wanted):
            if any(_visible_auth(prev) for prev_index, prev in steps if prev_index <= index):
                continue
            names = wanted[slug]
            origin = f" (found in {', '.join(names)})" if names else ""
            findings.append(
                f"{_label(rel, job, index, step)}: installs git dependency {slug}{origin} "
                "with no visible authentication "
                "(same step or earlier credential configuration; declare it in gh_public_repos if it is public)"
            )


def _check_tags(rel: str, job: str, steps: list[tuple[int, dict]], findings: list[str]) -> None:
    """A tag a step verifies must exist locally: fetched by checkout
    (fetch-tags / full history) or by an explicit tag fetch anywhere in the
    job. Placeholders and expressions are not static tag claims."""
    fetched: set[str] = set()
    fetch_all = False
    verified: list[tuple[int, dict, str]] = []
    for index, step in steps:
        text = _run_text(step)
        if text:
            if TAG_FETCH.search(text):
                fetch_all = True
            fetched.update(TAG_REF.findall(text))
            if VERIFY_MARKER.search(text):
                verified.extend((index, step, match.group(0)) for match in TAG.finditer(text))
        if _is_checkout(step):
            with_ = _with(step)
            if with_.get("fetch-tags") is True or str(with_.get("fetch-depth")) == "0":
                fetch_all = True
            ref = str(with_.get("ref") or "").strip()
            if ref.startswith("refs/tags/"):
                fetched.add(ref[len("refs/tags/") :])
            elif ref and "${{" not in ref and TAG.fullmatch(ref):
                fetched.add(ref)
    for index, step, tag in verified:
        if fetch_all or tag in fetched:
            continue
        findings.append(
            f"{_label(rel, job, index, step)}: verifies tag {tag} without a tag fetch "
            "(add fetch-tags/fetch-depth: 0 on the checkout or an explicit refs/tags/ fetch)"
        )


def _check_workflow(
    repo: Path,
    rel: str,
    path: Path,
    cfg: Config,
    manifest_cache: dict[tuple[str, str], dict[str, tuple[str, ...]]],
    findings: list[str],
) -> None:
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        findings.append(f"{rel}: not parseable: {str(exc).splitlines()[0]}")
        return
    if document is None:
        return
    if not isinstance(document, dict):
        findings.append(f"{rel}: document top level must be a mapping")
        return
    jobs = document.get("jobs")
    if jobs is None:
        return
    if not isinstance(jobs, dict):
        findings.append(f"{rel}: `jobs` must be a mapping")
        return
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            findings.append(f"{rel}: job '{job_name}' must be a mapping")
            continue
        steps = job.get("steps")
        if steps is None:
            continue
        if not isinstance(steps, list):
            findings.append(f"{rel}: job '{job_name}': `steps` must be a sequence")
            continue
        parsed: list[tuple[int, dict]] = []
        for index, step in enumerate(steps, 1):
            if not isinstance(step, dict):
                findings.append(f"{rel}: job '{job_name}' step {index} must be a mapping with `uses` or `run`")
                continue
            parsed.append((index, step))
            _check_step_shape(repo, rel, str(job_name), index, step, findings)
        _check_nested_verification(rel, str(job_name), parsed, cfg, findings)
        _check_credentials(rel, str(job_name), parsed, findings)
        _check_installs(rel, str(job_name), parsed, cfg, repo, _job_workdir(job), manifest_cache, findings)
        _check_tags(rel, str(job_name), parsed, findings)
        compat = _check_playwright_compatibility(
            rel, str(job_name), job, parsed, cfg, repo, _job_workdir(job), findings
        )
        _check_playwright_browser_reuse(rel, str(job_name), job, parsed, cfg, compat, findings)


def _workflows(repo: Path) -> list[tuple[str, Path]]:
    base = repo / ".github" / "workflows"
    if not base.is_dir():
        return []
    return [
        (path.relative_to(repo).as_posix(), path)
        for path in sorted(base.iterdir())
        if path.is_file() and path.suffix in (".yml", ".yaml")
    ]


def check(repo: Path, cfg: Config) -> CheckResult:
    findings: list[str] = []
    manifest_cache: dict[tuple[str, str], dict[str, tuple[str, ...]]] = {}
    for rel, path in _workflows(repo):
        _check_workflow(repo, rel, path, cfg, manifest_cache, findings)
    return CheckResult(ok=not findings, findings=tuple(findings))
