"""Configuration settings and multi-project workspace loader for iacorrect."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE pairs from a .env file into os.environ without overwriting existing keys."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        if key and key not in os.environ:
            os.environ[key] = val


def _default_project_root() -> Path:
    load_dotenv(Path.cwd() / ".env")
    raw = os.getenv("IACORRECT_ROOT")
    return Path(raw).expanduser().resolve() if raw else Path.cwd().resolve()


@dataclass
class Settings:
    """Central configuration for indexing, retrieval, and LLM analysis."""

    project_root: Path = field(default_factory=_default_project_root)
    repo_dir: Path = None  # type: ignore[assignment]
    db_path: Path = None  # type: ignore[assignment]
    cache_dir: Path = None  # type: ignore[assignment]

    llm_base_url: str = field(
        default_factory=lambda: os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
    )
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "qwen4:32b"))
    summary_llm_base_url: str = field(
        default_factory=lambda: os.getenv(
            "SUMMARY_LLM_BASE_URL", os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
        )
    )
    summary_llm_model: str = field(
        default_factory=lambda: os.getenv("SUMMARY_LLM_MODEL", "qwen2.5-coder:7b")
    )
    summary_workers: int = field(default_factory=lambda: int(os.getenv("SUMMARY_WORKERS", "4")))
    embedding_model: str = field(
        default_factory=lambda: os.getenv(
            "EMBEDDING_MODEL",
            "jinaai/jina-embeddings-v2-base-code",
        )
    )
    embedding_dim: int = 768
    max_file_bytes: int = 1_000_000
    max_cochange_files: int = 15

    excluded_dirs: frozenset[str] = frozenset(
        {
            ".git",
            ".svn",
            ".iacorrect",
            ".cache",
            ".nuxt",
            ".output",
            ".next",
            ".svelte-kit",
            ".turbo",
            "dist",
            "target",
            "build",
            "coverage",
            "node_modules",
            "vendor",
            "third_party",
            "third-party",
            "__pycache__",
            ".venv",
            "venv",
            ".idea",
            ".mvn",
            ".gradle",
            ".vscode",
        }
    )
    excluded_extensions: frozenset[str] = frozenset(
        {
            ".class",
            ".jar",
            ".war",
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".ico",
            ".svg",
            ".pdf",
            ".zip",
            ".gz",
            ".tar",
            ".min.js",
            ".min.css",
            ".bin",
            ".exe",
        }
    )

    def __post_init__(self) -> None:
        self.project_root = Path(self.project_root).expanduser().resolve()
        load_dotenv(self.project_root / ".env")

        if self.repo_dir is None:
            env_repo = os.getenv("IACORRECT_REPO_DIR")
            self.repo_dir = Path(env_repo) if env_repo else self.project_root
        self.repo_dir = Path(self.repo_dir).expanduser().resolve()

        if self.db_path is None:
            env_db = os.getenv("IACORRECT_DB_PATH")
            self.db_path = Path(env_db) if env_db else self.project_root / ".iacorrect" / "index.db"
        self.db_path = Path(self.db_path).expanduser().resolve()

        if self.cache_dir is None:
            env_cache = os.getenv("IACORRECT_CACHE_DIR")
            xdg_cache = os.getenv("XDG_CACHE_HOME")
            base_cache = Path(xdg_cache) if xdg_cache else Path.home() / ".cache"
            self.cache_dir = (
                Path(env_cache) if env_cache else base_cache / "iacorrect" / "fastembed"
            )
        self.cache_dir = Path(self.cache_dir).expanduser().resolve()

    @classmethod
    def from_toml(cls, toml_path: Path | None = None) -> Settings:
        """Load unified Settings from .env + iacorrect.toml (if present)."""
        root = _default_project_root()
        load_dotenv(root / ".env")
        candidate = toml_path or (
            Path(os.getenv("IACORRECT_CONFIG"))
            if os.getenv("IACORRECT_CONFIG")
            else root / "iacorrect.toml"
        )
        if candidate.is_file():
            ws = WorkspaceConfig.from_toml(candidate)
            if ws.projects:
                first = next(iter(ws.projects))
                return ws.settings_for_project(first)
            return cls(
                project_root=ws.root_dir,
                cache_dir=ws.cache_dir,
                llm_base_url=ws.llm_base_url,
                llm_model=ws.llm_model,
                summary_llm_base_url=ws.summary_llm_base_url,
                summary_llm_model=ws.summary_llm_model,
                summary_workers=ws.summary_workers,
                embedding_model=ws.embedding_model,
            )
        return cls()


@dataclass
class ProjectConfig:
    """Configuration for a single repository inside a workspace."""

    name: str
    path: Path
    vcs: str = "auto"
    depends_on: list[str] = field(default_factory=list)
    description: str = ""
    db_path: Path | None = None


@dataclass
class WorkspaceConfig:
    """Multi-project workspace configuration loaded from iacorrect.toml."""

    root_dir: Path
    data_dir: Path
    cache_dir: Path
    llm_base_url: str
    llm_model: str
    embedding_model: str
    summary_llm_base_url: str = "http://localhost:11434/v1"
    summary_llm_model: str = "qwen2.5-coder:7b"
    summary_workers: int = 4
    projects: dict[str, ProjectConfig] = field(default_factory=dict)

    @classmethod
    def from_toml(cls, toml_path: Path) -> WorkspaceConfig:
        """Load workspace configuration from a TOML file."""
        resolved_toml = toml_path.expanduser().resolve()
        root_dir = resolved_toml.parent
        load_dotenv(root_dir / ".env")

        data = tomllib.loads(resolved_toml.read_text(encoding="utf-8"))
        llm_sec = data.get("llm") or {}
        emb_sec = data.get("embeddings") or {}
        storage_sec = data.get("storage") or {}

        raw_data_dir = storage_sec.get("data_dir") or "./data"
        data_dir = Path(raw_data_dir).expanduser()
        if not data_dir.is_absolute():
            data_dir = (root_dir / data_dir).resolve()
        else:
            data_dir = data_dir.resolve()

        raw_cache = storage_sec.get("cache_dir") or os.getenv("IACORRECT_CACHE_DIR")
        if raw_cache:
            cache_dir = Path(raw_cache).expanduser()
            if not cache_dir.is_absolute():
                cache_dir = (root_dir / cache_dir).resolve()
            else:
                cache_dir = cache_dir.resolve()
        else:
            cache_dir = (root_dir / ".cache" / "fastembed").resolve()

        llm_base_url = str(
            llm_sec.get("base_url") or os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
        )
        llm_model = str(llm_sec.get("model") or os.getenv("LLM_MODEL", "qwen4:32b"))
        summary_llm_base_url = str(
            llm_sec.get("summary_base_url") or os.getenv("SUMMARY_LLM_BASE_URL", llm_base_url)
        )
        summary_llm_model = str(
            llm_sec.get("summary_model") or os.getenv("SUMMARY_LLM_MODEL", "qwen2.5-coder:7b")
        )
        summary_workers = int(llm_sec.get("summary_workers") or os.getenv("SUMMARY_WORKERS", "4"))
        embedding_model = str(
            emb_sec.get("model")
            or os.getenv("EMBEDDING_MODEL", "jinaai/jina-embeddings-v2-base-code")
        )

        projects: dict[str, ProjectConfig] = {}
        for name, pdata in (data.get("projects") or {}).items():
            raw_path = Path(str(pdata["path"])).expanduser()
            proj_path = (
                raw_path.resolve() if raw_path.is_absolute() else (root_dir / raw_path).resolve()
            )

            raw_db = pdata.get("db_path")
            if raw_db:
                p_db = Path(str(raw_db)).expanduser()
                proj_db = p_db.resolve() if p_db.is_absolute() else (root_dir / p_db).resolve()
            else:
                proj_db = (data_dir / f"{name}.db").resolve()

            projects[name] = ProjectConfig(
                name=name,
                path=proj_path,
                vcs=str(pdata.get("vcs") or "auto"),
                depends_on=list(pdata.get("depends_on") or []),
                description=str(pdata.get("description") or ""),
                db_path=proj_db,
            )

        return cls(
            root_dir=root_dir,
            data_dir=data_dir,
            cache_dir=cache_dir,
            llm_base_url=llm_base_url,
            llm_model=llm_model,
            summary_llm_base_url=summary_llm_base_url,
            summary_llm_model=summary_llm_model,
            summary_workers=summary_workers,
            embedding_model=embedding_model,
            projects=projects,
        )

    def resolve_project_chain(self, project_name: str) -> list[ProjectConfig]:
        """Return [primary, *transitive_deps] in topological order, raising ValueError on missing project or cycle."""
        if project_name not in self.projects:
            raise ValueError(f"Unknown project: '{project_name}'")

        ordered: list[ProjectConfig] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(name: str) -> None:
            if name in visiting:
                raise ValueError(f"Cyclic dependency detected involving '{name}'")
            if name in visited:
                return
            if name not in self.projects:
                raise ValueError(f"Missing dependency project: '{name}'")
            visiting.add(name)
            proj = self.projects[name]
            ordered.append(proj)
            for dep in proj.depends_on:
                dfs(dep)
            visiting.remove(name)
            visited.add(name)

        dfs(project_name)
        return ordered

    def settings_for_project(self, project_name: str) -> Settings:
        """Create a Settings instance configured for a specific project."""
        if project_name not in self.projects:
            raise ValueError(f"Unknown project: '{project_name}'")
        proj = self.projects[project_name]
        return Settings(
            project_root=self.root_dir,
            repo_dir=proj.path,
            db_path=proj.db_path or (self.data_dir / f"{proj.name}.db"),
            cache_dir=self.cache_dir,
            llm_base_url=self.llm_base_url,
            llm_model=self.llm_model,
            summary_llm_base_url=self.summary_llm_base_url,
            summary_llm_model=self.summary_llm_model,
            summary_workers=self.summary_workers,
            embedding_model=self.embedding_model,
        )
