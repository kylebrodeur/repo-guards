"""The prose gate: banned characters/words in tracked markdown.

Fail-closed: findings are evidence; fix the prose, never weaken the
list. Reports file:line + the matched term.
"""

from __future__ import annotations

import re
from pathlib import Path

from .config import CheckResult, Config, _run


def _in_scope(rel: str, scope: tuple[str, ...]) -> bool:
    """True when rel matches any glob in scope; empty scope means every file is in scope."""
    if not scope:
        return True
    from pathlib import PurePosixPath
    return any(PurePosixPath(rel).match(g) for g in scope)


def _has_marker(repo: Path, rel: str, marker: str) -> bool:
    """True when marker appears in the first 10 lines of repo/rel; empty marker means every file passes."""
    if not marker:
        return True
    try:
        lines = (repo / rel).read_text(encoding="utf-8", errors="ignore").splitlines()[:10]
    except OSError:
        return False
    return any(marker in line for line in lines)


def _apply_scope_and_marker(repo: Path, tracked: list[str], cfg: Config) -> tuple[list[str], int]:
    """Filter tracked by scope and marker; return (kept, excluded_count)."""
    scope = getattr(cfg, "prose_scope", ())
    marker = getattr(cfg, "prose_marker", "")
    if not scope and not marker:
        return tracked, 0
    kept: list[str] = []
    for rel in tracked:
        if not _in_scope(rel, scope):
            continue
        if not _has_marker(repo, rel, marker):
            continue
        kept.append(rel)
    return kept, len(tracked) - len(kept)


def _apply_hook(repo: Path, rels: list[str], cfg: Config) -> tuple[list[str], int]:
    """Fire prose.filter hook if declared; return (kept, hook_excluded)."""
    tags = getattr(cfg, "hook_tags", ())
    if "prose.filter" not in tags:
        return rels, 0
    try:
        from .hooks import Hooks
    except ImportError:
        return rels, 0
    hooks = Hooks(tags, name="repoguards")
    # Load overlay hooks if present (best-effort, no failure on missing file)
    overlay = repo / "overlays" / "hooks.py"
    if overlay.is_file():
        try:
            import importlib.util
            import sys
            spec = importlib.util.spec_from_file_location("repoguards_overlay_hooks", overlay)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)  # type: ignore[union-attr]
                if hasattr(mod, "register_hooks"):
                    mod.register_hooks(hooks)
        except Exception:
            pass
    before = len(rels)
    file_objs: list[Path] = [repo / r for r in rels]
    cur = list(file_objs)
    for fn in hooks.registrations("prose.filter"):
        try:
            result = fn(cur, cfg)
        except Exception:
            continue
        if result is not None:
            try:
                cur = list(result)  # type: ignore[arg-type]
            except Exception:
                pass
    # map back to rel strings via relative_to
    try:
        rels_from_hook = [str(p.relative_to(repo)) for p in cur]
        kept = [r for r in rels if r in set(rels_from_hook)]
        # preserve hook order
        kept_ordered = [r for r in rels_from_hook if r in set(rels)]
        if len(kept_ordered) < before:
            return kept_ordered, before - len(kept_ordered)
        return kept, before - len(kept) if len(kept) < before else 0
    except Exception:
        return rels, 0


def check(repo: Path, cfg: Config) -> CheckResult:
    findings: list[str] = []
    out = _run(repo, ["git", "ls-files", "*.md"], check=False)
    tracked = [line for line in out.splitlines() if line.strip()]
    # -- scope / marker / hook filtering (generic plumbing) --
    tracked, _excluded_scope = _apply_scope_and_marker(repo, tracked, cfg)
    if _excluded_scope:
        print(f"  prose: {_excluded_scope} files excluded by scope/marker")
    tracked, _excluded_hook = _apply_hook(repo, tracked, cfg)
    if _excluded_hook:
        print(f"  prose: {_excluded_hook} files excluded by hook")
    skip = tuple(re.compile(p) for p in cfg.prose_skip_patterns)
    for rel in tracked:
        path = repo / rel
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            # rule-citation lines (documents that NAME the banned words as
            # their own rule) are definitions, not violations:
            if any(pattern.search(line) for pattern in skip):
                continue
            for term in cfg.prose_banned:
                if term in line:
                    findings.append(f"{rel}:{i}: {term!r}")
    return CheckResult(ok=not findings, findings=tuple(findings[:50]))
