"""Énumération des fichiers du dépôt : ignores Git/SVN, exclusions de répertoires et d'extensions, détection des fichiers supportés."""

from __future__ import annotations

import fnmatch
import os
import subprocess
from pathlib import Path

from iacorrect.config import Settings
from iacorrect.extractors import get_extractor


def _ix():
    """Accès à la façade du paquet (ancre de namespace pour les patches tests)."""
    from iacorrect import indexer as _pkg

    return _pkg


def _is_git_ignored(repo_dir: Path, rel_path: str) -> bool:
    """Check whether rel_path is ignored by .gitignore (via git check-ignore or fnmatch fallback)."""
    if (repo_dir / ".git").exists():
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "check-ignore", "-q", "--", rel_path],
            capture_output=True,
        )
        return res.returncode == 0
    gi = repo_dir / ".gitignore"
    if not gi.is_file():
        return False
    norm = rel_path.replace("\\", "/")
    for raw in gi.read_text(encoding="utf-8", errors="replace").splitlines():
        pat = raw.strip()
        if not pat or pat.startswith("#") or pat.startswith("!"):
            continue
        pat_clean = pat.lstrip("/").rstrip("/")
        if (
            fnmatch.fnmatch(norm, pat_clean)
            or fnmatch.fnmatch(Path(norm).name, pat_clean)
            or norm.startswith(f"{pat_clean}/")
        ):
            return True
    return False


_SVN_IGNORE_CACHE: dict[Path, dict[str, tuple[str, ...]] | None] = {}


def _parse_svn_propget_recursive(output: str) -> dict[str, tuple[str, ...]]:
    """Parse ``svn propget -R svn:ignore`` output into {dir_rel: (patterns, ...)}.

    svn prints a path header line (``foo :``) followed by one pattern per line;
    both indented and non-indented pattern lines are accepted. ``!``-negated
    patterns are skipped (not supported, same as the gitignore fallback).
    """
    result: dict[str, list[str]] = {}
    current: str | None = None
    for raw in output.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if not line[0].isspace() and line.endswith(":"):
            header = line[:-1].rstrip()
            current = "" if header in (".", "./") else header
            result.setdefault(current, [])
        elif current is not None:
            pat = line.strip()
            if pat and not pat.startswith("!"):
                result[current].append(pat)
    return {k: tuple(v) for k, v in result.items() if v}


def _load_svn_ignores(repo_dir: Path) -> dict[str, tuple[str, ...]] | None:
    """Read svn:ignore properties recursively (cached per repo).

    Returns None when the directory is not an SVN working copy, when the svn
    binary is unavailable, or when the command fails — callers then simply
    apply no svn-based exclusions (previous behavior).
    """
    if not (repo_dir / ".svn").exists():
        return None
    if repo_dir in _SVN_IGNORE_CACHE:
        return _SVN_IGNORE_CACHE[repo_dir]
    result: dict[str, tuple[str, ...]] | None = None
    try:
        res = subprocess.run(
            ["svn", "--non-interactive", "propget", "-R", "svn:ignore", "."],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
        )
        if res.returncode == 0:
            result = _parse_svn_propget_recursive(res.stdout)
    except (OSError, subprocess.TimeoutExpired):
        result = None
    _SVN_IGNORE_CACHE[repo_dir] = result
    return result


def _is_svn_ignored(rel_path: str, ignores: dict[str, tuple[str, ...]] | None) -> bool:
    """Check whether rel_path (or an ancestor directory) matches an svn:ignore pattern.

    Patterns are matched against the entry name and the path relative to the
    property-owning directory, at every ancestor level (root included).
    """
    if not ignores:
        return False
    parts = rel_path.replace("\\", "/").split("/")
    for i in range(len(parts)):
        pats = ignores.get("/".join(parts[:i]))
        if not pats:
            continue
        entry = "/".join(parts[i:])
        if any(fnmatch.fnmatch(entry, pat) or fnmatch.fnmatch(parts[i], pat) for pat in pats):
            return True
    return False


def _ensure_iacorrect_gitignored(repo_dir: Path, db_path: Path) -> None:
    """Ensure .iacorrect/ is ignored in Git when storing the DB inside the repository."""
    if not (repo_dir / ".git").exists():
        return
    try:
        in_iacorrect = db_path.resolve().is_relative_to((repo_dir / ".iacorrect").resolve())
    except OSError:
        return
    if not in_iacorrect:
        return
    gi = repo_dir / ".gitignore"
    existing = gi.read_text(encoding="utf-8", errors="replace") if gi.is_file() else ""
    if any(line.strip() in (".iacorrect", ".iacorrect/") for line in existing.splitlines()):
        return
    prefix = "" if not existing or existing.endswith("\n") else "\n"
    gi.write_text(f"{existing}{prefix}.iacorrect/\n", encoding="utf-8")


_VENDOR_PATH_MARKERS = (
    "/draco/",
    "/vendor/",
    "/third_party/",
    "/third-party/",
    "/plugins/vendor/",
)


_GENERATED_JS_MARKERS = (
    "wasmBinaryFile",
    "draco_decoder",
    "var Module=",
    "var Module =",
    "/* eslint-disable */",
    "@generated",
    "DO NOT EDIT",
)


def _is_minified_js(full_path: Path, rel_path: str = "") -> bool:
    """Detect minified, vendorized, or generated JS bundles."""
    norm = rel_path.replace("\\", "/").lower()
    if any(marker in f"/{norm}" for marker in _VENDOR_PATH_MARKERS):
        return True
    if not full_path.name.lower().endswith((".js", ".mjs", ".cjs")):
        return False
    try:
        file_size = full_path.stat().st_size
        with full_path.open("rb") as fh:
            sample = fh.read(32_768).decode("utf-8", errors="replace")
    except OSError:
        return False
    if any(marker in sample[:2048] for marker in _GENERATED_JS_MARKERS):
        return True
    lines = [line for line in sample.splitlines() if line]
    if not lines:
        return False
    if any(len(line) > 1500 for line in lines):
        return True
    avg_len = sum(len(line) for line in lines) / len(lines)
    return file_size > 20_000 and avg_len > 300


def _dir_excluded(name: str, excluded_dirs: frozenset[str]) -> bool:
    """Whether a directory name is excluded (exact match, or glob for wildcard entries)."""
    if name in excluded_dirs:
        return True
    return any(
        fnmatch.fnmatch(name, pat)
        for pat in excluded_dirs
        if "*" in pat or "?" in pat or "[" in pat
    )


def _matches_exclude_pattern(rel_path: str, settings: Settings) -> bool:
    if not settings.exclude_patterns:
        return False
    norm = rel_path.replace("\\", "/")
    fname = Path(norm).name
    return any(
        fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(fname, pat)
        for pat in settings.exclude_patterns
    )


def _looks_binary(path: Path) -> bool:
    """True si les premiers octets contiennent un NUL — heuristique texte/binaire
    (celle de git notamment). Utilisée par le repli texte brut des corpus."""
    try:
        with path.open("rb") as fh:
            return b"\x00" in fh.read(8192)
    except OSError:
        return True


def _rejection_reason(
    rel_path: str, settings: Settings, check_gitignore: bool = True
) -> str | None:
    """Why ``rel_path`` is not indexable, or ``None`` when it is supported.

    Single source of truth for the support predicate (extensions, exclusions,
    ignores, size, minification). The reason string lets callers explain a
    rejection — ``"no_extractor"`` feeds the ``unindexed_extensions`` stat
    (extensions present in the repo but without a registered extractor).
    """
    p = Path(rel_path)
    if any(_dir_excluded(part, settings.excluded_dirs) for part in p.parts):
        return "excluded_dir"
    if p.name.upper() == "CACHEDIR.TAG":
        return "cachedir"
    if _matches_exclude_pattern(rel_path, settings):
        return "exclude_pattern"
    name = p.name.lower()
    if any(name.endswith(ext) for ext in settings.excluded_extensions):
        return "excluded_ext"
    extractor = get_extractor(rel_path, allow_generic_text=settings.allow_generic_text)
    if extractor is None:
        return "no_extractor"
    full = settings.repo_dir / rel_path
    if not full.is_file():
        return "not_a_file"
    if full.stat().st_size > settings.max_file_bytes:
        return "oversize"
    if _is_minified_js(full, rel_path):
        return "minified"
    # Repli texte brut (corpus « tout format », lot F) : les binaires
    # (images, archives…) ne sont pas du texte — rejetés par sniff du
    # premier bloc. Sans repli, get_extractor(rel_path) reste None et le
    # fichier est simplement ignoré (comportement historique).
    if (
        settings.allow_generic_text
        and get_extractor(rel_path) is None
        and _looks_binary(full)
    ):
        return "binary"
    if check_gitignore and _is_git_ignored(settings.repo_dir, rel_path):
        return "gitignored"
    if _is_svn_ignored(rel_path, _ix()._load_svn_ignores(settings.repo_dir)):
        return "svn_ignored"
    return None


def _is_supported_file(rel_path: str, settings: Settings, check_gitignore: bool = True) -> bool:
    return _rejection_reason(rel_path, settings, check_gitignore) is None


def _walk_repo(
    settings: Settings, unindexed: dict[str, int] | None = None
) -> list[str]:
    """Full-scan entry point: enumerate candidate files, then filter each one
    through _is_supported_file — the single source of truth for extensions,
    exclusions, ignores, size and minification checks.

    Git enumerates tracked + untracked non-ignored files itself, so per-file
    gitignore checks are skipped there; the filesystem branch relies on
    _is_supported_file for gitignore/svn:ignore filtering. Directory pruning
    during the walk is a performance optimization only (the per-file predicate
    re-checks every path component anyway).

    ``unindexed`` (optional accumulator) collects, per file extension, the
    count of in-scope files rejected solely because no extractor matches them
    — surfaced by ``stats`` as ``unindexed_extensions``.
    """
    if (settings.repo_dir / ".git").exists():
        out = subprocess.run(
            [
                "git",
                "-c",
                "core.quotePath=false",
                "-C",
                str(settings.repo_dir),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        raw_paths = [line.strip() for line in out.splitlines() if line.strip()]
        check_gitignore = False
    else:
        raw_paths = []
        svn_ignores = _ix()._load_svn_ignores(settings.repo_dir)
        for dirpath, dirnames, filenames in os.walk(str(settings.repo_dir)):
            dirnames[:] = sorted(
                d for d in dirnames if not _dir_excluded(d, settings.excluded_dirs)
            )
            rel_dir = Path(dirpath).relative_to(settings.repo_dir).as_posix()
            if svn_ignores and rel_dir != ".":
                dirnames[:] = [
                    d for d in dirnames if not _is_svn_ignored(f"{rel_dir}/{d}", svn_ignores)
                ]
            raw_paths.extend(
                (Path(dirpath) / fname).relative_to(settings.repo_dir).as_posix()
                for fname in filenames
            )
        check_gitignore = True
    files: list[str] = []
    for rel in sorted(set(raw_paths)):
        reason = _rejection_reason(rel, settings, check_gitignore=check_gitignore)
        if reason is None:
            files.append(rel)
        elif unindexed is not None and reason == "no_extractor":
            ext = Path(rel).suffix.lower()
            if ext:  # files without extension have no extension to report
                unindexed[ext] = unindexed.get(ext, 0) + 1
    return files
