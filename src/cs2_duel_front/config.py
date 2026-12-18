"""Runtime configuration and path resolution (strictly isolating private model storage)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HF_MODEL_REPO = "OliverArt5500/cs2-aim-mistakes-models"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_ARMED_BATCH_SIZE = 8


def _parse_dotenv_file(env_path: Path) -> dict[str, str]:
    """Parse key=value pairs from a .env file without mutating global os.environ."""
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        clean_key = key.strip()
        clean_val = val.strip().strip("'").strip('"')
        if clean_key:
            values[clean_key] = clean_val
    return values


def _is_valid_hf_token(token: str | None) -> bool:
    if not token:
        return False
    t = token.strip()
    return bool(t and "replace_with" not in t.lower() and not t.lower().startswith("your"))


@dataclass(slots=True)
class AppConfig:
    """Explicit backend configuration with strict separation of static UI and private models."""

    project_root: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    hf_model_repo: str = DEFAULT_HF_MODEL_REPO
    hf_token: str | None = field(default=None, repr=False)
    pinned_model_version: str | None = None
    engine_repo_dir: Path | None = None
    local_model_search_dirs: list[Path] = field(default_factory=list)
    private_models_cache_dir: Path = field(init=False)
    storage_dir: Path = field(init=False)
    temp_upload_dir: Path = field(init=False)
    mesh_dir: Path | None = None
    map_cache_dir: Path | None = None
    check_hf_on_startup: bool = True
    armed_batch_size: int = DEFAULT_ARMED_BATCH_SIZE

    def __post_init__(self) -> None:
        self.project_root = Path(self.project_root).resolve()
        self.private_models_cache_dir = self.project_root / ".models_cache"
        self.storage_dir = self.project_root / "data" / "store"
        self.temp_upload_dir = self.project_root / "data" / "_tmp_uploads"

    @classmethod
    def from_env(cls, project_root: str | Path | None = None) -> AppConfig:
        root = (
            Path(project_root).resolve()
            if project_root is not None
            else Path(__file__).resolve().parents[2]
        )
        local_env = _parse_dotenv_file(root / ".env")

        def _get_setting(name: str, default: str | None = None) -> str | None:
            return os.environ.get(name) or local_env.get(name) or default

        engine_raw = _get_setting("CS2_ENGINE_REPO_DIR")
        if engine_raw:
            cand = Path(engine_raw)
            engine_dir = (cand if cand.is_absolute() else (root / cand)).resolve()
        else:
            sibling = (root.parent / "cs2 duel win prob estimate").resolve()
            engine_dir = sibling if sibling.is_dir() else None

        sibling_env = _parse_dotenv_file(engine_dir / ".env") if engine_dir else {}

        raw_token = (
            os.environ.get("HF_TOKEN")
            or local_env.get("HF_TOKEN")
            or sibling_env.get("HF_TOKEN")
        )
        hf_token = raw_token.strip() if _is_valid_hf_token(raw_token) else None

        hf_repo = (
            _get_setting("HF_MODEL_REPO")
            or sibling_env.get("HF_MODEL_REPO")
            or DEFAULT_HF_MODEL_REPO
        )
        if "your-username" in hf_repo:
            hf_repo = DEFAULT_HF_MODEL_REPO

        host = _get_setting("CS2_FRONT_HOST", DEFAULT_HOST) or DEFAULT_HOST
        port_str = _get_setting("CS2_FRONT_PORT", str(DEFAULT_PORT)) or str(DEFAULT_PORT)
        pinned = _get_setting("CS2_PINNED_MODEL_VERSION")
        if pinned:
            pinned = pinned.strip() or None

        search_dirs: list[Path] = []
        extra_models_dir = _get_setting("CS2_LOCAL_MODELS_DIR")
        if extra_models_dir:
            p = Path(extra_models_dir)
            search_dirs.append((p if p.is_absolute() else (root / p)).resolve())

        search_dirs.append((root / ".models_cache" / "versions").resolve())
        if engine_dir is not None:
            sibling_models = (engine_dir / "data" / "models").resolve()
            search_dirs.append(sibling_models)

        mesh_dir: Path | None = None
        map_cache_dir: Path | None = None
        if engine_dir is not None:
            cand_mesh = (engine_dir / "data" / "meshes").resolve()
            if cand_mesh.is_dir():
                mesh_dir = cand_mesh
            cand_cache = (engine_dir / "data" / "map_cache").resolve()
            if cand_cache.is_dir():
                map_cache_dir = cand_cache

        check_hf_flag = (_get_setting("CS2_CHECK_HF_ON_STARTUP", "1") or "1").strip().lower()
        check_hf = check_hf_flag not in {"0", "false", "no"}

        raw_batch_size = (
            _get_setting("CS2_ARMED_BATCH_SIZE")
            or _get_setting("ARMED_BATCH_SIZE")
            or _get_setting("BATCH_SIZE")
        )
        try:
            parsed_batch_size = (
                int(str(raw_batch_size).strip())
                if raw_batch_size is not None and str(raw_batch_size).strip()
                else DEFAULT_ARMED_BATCH_SIZE
            )
        except ValueError:
            parsed_batch_size = DEFAULT_ARMED_BATCH_SIZE
        armed_batch_size = max(1, min(64, parsed_batch_size))

        return cls(
            project_root=root,
            host=host,
            port=int(port_str),
            hf_model_repo=hf_repo,
            hf_token=hf_token,
            pinned_model_version=pinned,
            engine_repo_dir=engine_dir,
            local_model_search_dirs=search_dirs,
            mesh_dir=mesh_dir,
            map_cache_dir=map_cache_dir,
            check_hf_on_startup=check_hf,
            armed_batch_size=armed_batch_size,
        )
