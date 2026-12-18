"""Backend-only versioned `vN` model discovery and isolated inference service.

Follows the sequential `v1`, `v2`, ..., `v5`, `v6`, ... naming convention:
1. Checks Hugging Face (`OliverArt5500/cs2-aim-mistakes-models`) for the newest `vN` git tag.
2. Checks local private cache & sibling engine `data/models/vN` directories.
3. Picks the highest integer `N` (`v10 > v6 > v5`), downloading from HF into backend-private
   `.models_cache/` if remote is newer than local, or falling back cleanly to local `vN` offline.
4. Model weights, `.joblib` artifacts, filesystem paths, and calibration internals are NEVER
   exposed outside this backend module.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cs2_duel_front.config import AppConfig

logger = logging.getLogger(__name__)

MODEL_VERSION_RE = re.compile(r"^v([1-9]\d*)$")

_REQUIRED_BUNDLE_FILES = (
    "metadata.json",
    "frame_a_ebm.joblib",
    "frame_a_lgbm.joblib",
    "frame_b_ebm.joblib",
    "frame_b_lgbm.joblib",
)


def parse_version_number(version_tag: str) -> int | None:
    """Parse sequential model tag (`v5` -> `5`, `v12` -> `12`), returning None if invalid."""
    m = MODEL_VERSION_RE.match(version_tag.strip())
    return int(m.group(1)) if m else None


def sort_model_versions_desc(versions: list[str] | set[str]) -> list[str]:
    """Return valid `vN` tags sorted strictly by descending integer `N` (`v10` before `v9`)."""
    valid: list[tuple[int, str]] = []
    seen: set[str] = set()
    for tag in versions:
        clean = tag.strip()
        if clean in seen:
            continue
        num = parse_version_number(clean)
        if num is not None:
            seen.add(clean)
            valid.append((num, clean))
    valid.sort(key=lambda pair: pair[0], reverse=True)
    return [tag for _, tag in valid]


def is_valid_bundle_dir(path: Path) -> bool:
    """Return True if `path` contains a complete saved `AimModelBundle`."""
    if not path.is_dir():
        return False
    return all((path / fname).is_file() for fname in _REQUIRED_BUNDLE_FILES)


def discover_local_model_bundles(search_dirs: list[Path]) -> dict[str, Path]:
    """Scan local model directories for valid `vN` bundles (first match wins per version)."""
    found: dict[str, Path] = {}
    for base in search_dirs:
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if not child.is_dir():
                continue
            ver_num = parse_version_number(child.name)
            if ver_num is None or child.name in found:
                continue
            if is_valid_bundle_dir(child):
                found[child.name] = child.resolve()
    return found


def query_hf_model_versions(repo_id: str, hf_token: str | None) -> list[str]:
    """Query `vN` git tags on Hugging Face Hub; returns `[]` cleanly when offline or unauthenticated."""
    try:
        from huggingface_hub import HfApi
    except ImportError:
        logger.warning("huggingface_hub not installed; skipping remote model check.")
        return []

    try:
        api = HfApi(token=hf_token)
        refs = api.list_repo_refs(repo_id=repo_id, repo_type="model")
        raw_tags = [str(t.name) for t in getattr(refs, "tags", [])]
        return sort_model_versions_desc(raw_tags)
    except Exception as exc:  # noqa: BLE001 - graceful fallback to local models offline
        logger.info("Hugging Face tag check unavailable (%s); using local model bundles.", type(exc).__name__)
        return []


def download_hf_bundle_to_private_cache(
    *,
    repo_id: str,
    version: str,
    private_cache_dir: Path,
    hf_token: str | None,
) -> Path:
    """Download `versions/<version>/**` from Hugging Face into backend-private `.models_cache`."""
    if parse_version_number(version) is None:
        raise ValueError(f"Invalid model version tag: {version!r}")

    from huggingface_hub import snapshot_download

    private_cache_dir.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=repo_id,
        repo_type="model",
        revision=version,
        local_dir=str(private_cache_dir),
        allow_patterns=[f"versions/{version}/**"],
        token=hf_token,
    )
    bundle_dir = (private_cache_dir / "versions" / version).resolve()
    if not is_valid_bundle_dir(bundle_dir):
        raise FileNotFoundError(f"Downloaded bundle for {version} is incomplete.")
    return bundle_dir


class IsolatedModelService:
    """Holds the newest `vN` model bundle strictly inside Python memory for demo scoring."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._lock = threading.RLock()
        self._bundle: Any | None = None
        self._raycaster_cache: Any | None = None
        self._reachability_cache: Any | None = None
        self._active_version: str | None = None
        self._available_versions: list[str] = []
        self._status_message: str | None = None
        self._ensure_engine_importable()

    def _ensure_engine_importable(self) -> None:
        if self._config.engine_repo_dir is not None:
            src_dir = (self._config.engine_repo_dir / "src").resolve()
            if src_dir.is_dir() and str(src_dir) not in sys.path:
                sys.path.insert(0, str(src_dir))

    @property
    def active_version(self) -> str | None:
        with self._lock:
            return self._active_version

    @property
    def available_versions(self) -> list[str]:
        with self._lock:
            return list(self._available_versions)

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._bundle is not None

    @property
    def status_message(self) -> str | None:
        with self._lock:
            return self._status_message

    def refresh_and_load_newest(self, *, check_hf: bool | None = None) -> str:
        """Discover the newest `vN` model across HF + local bundles and load it if needed."""
        do_hf = self._config.check_hf_on_startup if check_hf is None else check_hf

        local_bundles = discover_local_model_bundles(self._config.local_model_search_dirs)
        hf_versions = (
            query_hf_model_versions(self._config.hf_model_repo, self._config.hf_token)
            if do_hf
            else []
        )

        all_versions = sort_model_versions_desc(set(local_bundles.keys()) | set(hf_versions))
        if not all_versions:
            msg = "No vN model bundles found on Hugging Face or in local model directories."
            with self._lock:
                self._available_versions = []
                self._status_message = msg
            raise RuntimeError(msg)

        if self._config.pinned_model_version:
            pinned = self._config.pinned_model_version.strip()
            if parse_version_number(pinned) is None:
                raise ValueError(f"CS2_PINNED_MODEL_VERSION must match 'vN', got {pinned!r}")
            candidates = [pinned]
        else:
            candidates = all_versions

        from cs2_aim_mistakes import MapRaycasterCache, MapReachabilityCache, load_model_bundle

        last_err: Exception | None = None
        for candidate_ver in candidates:
            with self._lock:
                if self._bundle is not None and self._active_version == candidate_ver:
                    self._available_versions = all_versions
                    self._status_message = f"Active model {candidate_ver} ready."
                    return candidate_ver

            bundle_dir = local_bundles.get(candidate_ver)
            if bundle_dir is None and candidate_ver in hf_versions:
                try:
                    bundle_dir = download_hf_bundle_to_private_cache(
                        repo_id=self._config.hf_model_repo,
                        version=candidate_ver,
                        private_cache_dir=self._config.private_models_cache_dir,
                        hf_token=self._config.hf_token,
                    )
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    logger.warning(
                        "Could not download %s from Hugging Face (%s); trying local fallback.",
                        candidate_ver,
                        type(exc).__name__,
                    )
                    continue

            if bundle_dir is None:
                continue

            try:
                loaded_bundle = load_model_bundle(bundle_dir)
                if not getattr(loaded_bundle, "has_continuous_models", False):
                    logger.warning(
                        "Skipping model %s because it lacks continuous duel win probability models.",
                        candidate_ver,
                    )
                    continue

                rc_cache = MapRaycasterCache(mesh_dir=self._config.mesh_dir, use_awpy_cache=True)
                reach_kwargs: dict[str, Any] = {"raycaster_cache": rc_cache}
                if self._config.map_cache_dir is not None:
                    reach_kwargs["cache_dir"] = self._config.map_cache_dir
                reach_cache = MapReachabilityCache(**reach_kwargs)

                with self._lock:
                    self._bundle = loaded_bundle
                    self._raycaster_cache = rc_cache
                    self._reachability_cache = reach_cache
                    self._active_version = str(loaded_bundle.model_version or candidate_ver)
                    self._available_versions = all_versions
                    self._status_message = f"Active model {self._active_version} ready."
                    return self._active_version
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                logger.warning("Failed loading model bundle %s: %s", candidate_ver, type(exc).__name__)
                continue

        err_detail = f" ({type(last_err).__name__})" if last_err else ""
        msg = f"Unable to load any valid continuous vN model bundle{err_detail}."
        with self._lock:
            self._available_versions = all_versions
            self._status_message = msg
        raise RuntimeError(msg)

    def score_demo_path(
        self,
        demo_path: Path,
        *,
        progress_cb: Callable[[str, int, str | None, int | None], None] | None = None,
    ) -> dict[str, Any]:
        """Run the decoupled `cs2_aim_mistakes` pipeline with live stage-by-stage progress."""
        with self._lock:
            if self._bundle is None:
                self.refresh_and_load_newest()
            bundle = self._bundle
            rc_cache = self._raycaster_cache
            reach_cache = self._reachability_cache
            ver = self._active_version or "latest"

        assert bundle is not None

        def _notify(
            label: str,
            pct: int,
            map_name: str | None = None,
            valid_duels: int | None = None,
        ) -> None:
            logger.info("[CS2 %s] %s (%d%%)", ver, label, pct)
            if progress_cb is not None:
                progress_cb(label, pct, map_name, valid_duels)

        from cs2_aim_mistakes.duels import duel_logs_to_tables
        from cs2_aim_mistakes.ingestion.archive import open_demo_path
        from cs2_aim_mistakes.parsing import parse_demo
        from cs2_aim_mistakes.pipelines.aim_rating import compute_raw_aim_ratings
        from cs2_aim_mistakes.pipelines.extraction import extract_duels_from_parsed

        is_compressed = demo_path.suffix.lower() != ".dem"
        if is_compressed:
            _notify(f"Step 1/4 · Decompressing {demo_path.suffix.lower()} archive...", 12)
        else:
            _notify("Step 1/4 · Opening uncompressed .dem replay...", 15)

        with self._lock, open_demo_path(demo_path, temp_dir=self._config.temp_upload_dir) as raw_dem:
            _notify("Step 2/4 · Parsing 64-tick CS2 events & combat telemetry...", 32)
            parsed = parse_demo(raw_dem, temp_dir=self._config.temp_upload_dir)
            mname = parsed.match_meta.map_name
            n_rounds = parsed.match_meta.rounds_parsed

            _notify(
                f"Step 3/4 · 3D Embree raycasting & duel gating on {mname} ({n_rounds} rounds)...",
                58,
                map_name=mname,
            )
            report = extract_duels_from_parsed(
                parsed,
                raycaster_cache=rc_cache,
            )
            duels_df, shots_df, frames_df = duel_logs_to_tables(report.duels)
            names = {p.steamid64: p.name for p in report.match_meta.players if p.steamid64}

            _notify(
                f"Step 4/4 · Scoring {report.valid_aim_duels} aim duels & coaching issues ({ver})...",
                82,
                map_name=mname,
                valid_duels=report.valid_aim_duels,
            )
            result = compute_raw_aim_ratings(
                bundle,
                duels_df,
                shots_df,
                frames_df,
                pre_duel_ticks=64,
                stride_ticks=4,
                model="ebm",
                reachability_cache=reach_cache,
                player_names=names,
                include_issues=True,
            )
            result["match_meta"] = report.match_meta.model_dump(mode="json")
            result["total_engagements"] = report.total_engagements
            result["valid_aim_duels"] = report.valid_aim_duels
            _notify(
                f"Completed {mname} ({report.valid_aim_duels} valid aim duels)",
                100,
                map_name=mname,
                valid_duels=report.valid_aim_duels,
            )
            return dict(result)
