"""Tests for sequential `vN` model version resolution (`v5`, `v6`, ..., `v10`) and fallback."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from cs2_duel_front.config import AppConfig
from cs2_duel_front.model_registry import (
    IsolatedModelService,
    discover_local_model_bundles,
    parse_version_number,
    sort_model_versions_desc,
)


def _create_dummy_bundle_files(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for fname in (
        "metadata.json",
        "frame_a_ebm.joblib",
        "frame_a_lgbm.joblib",
        "frame_b_ebm.joblib",
        "frame_b_lgbm.joblib",
    ):
        (folder / fname).write_text("{}", encoding="utf-8")


def test_parse_and_numeric_sort_model_versions() -> None:
    assert parse_version_number("v5") == 5
    assert parse_version_number("v10") == 10
    assert parse_version_number("v0") is None
    assert parse_version_number("v5.1") is None
    assert parse_version_number("latest") is None

    # Must sort numerically (v10 > v9 > v6 > v5), never lexicographically
    ordered = sort_model_versions_desc(["v2", "v10", "v5", "invalid", "v9", "v6", "v5"])
    assert ordered == ["v10", "v9", "v6", "v5", "v2"]


def test_discover_local_bundles_and_future_v6_upgrade(tmp_path: Path) -> None:
    models_root = tmp_path / "models"
    _create_dummy_bundle_files(models_root / "v4")
    _create_dummy_bundle_files(models_root / "v5")
    (models_root / "v7_incomplete").mkdir(parents=True)

    found = discover_local_model_bundles([models_root])
    assert set(found.keys()) == {"v4", "v5"}
    assert sort_model_versions_desc(set(found.keys()))[0] == "v5"

    # Adding v6 following the naming convention automatically makes v6 newest
    _create_dummy_bundle_files(models_root / "v6")
    found_after = discover_local_model_bundles([models_root])
    assert sort_model_versions_desc(set(found_after.keys()))[0] == "v6"


def test_hf_newer_version_falls_back_to_local_v5_when_download_unavailable(tmp_path: Path) -> None:
    models_root = tmp_path / "models"
    _create_dummy_bundle_files(models_root / "v5")

    cfg = AppConfig(
        project_root=tmp_path,
        local_model_search_dirs=[models_root],
        check_hf_on_startup=True,
    )
    svc = IsolatedModelService(cfg)

    class _DummyBundle:
        model_version = "v5"
        has_continuous_models = True

    with (
        patch("cs2_duel_front.model_registry.query_hf_model_versions", return_value=["v6", "v5"]),
        patch(
            "cs2_duel_front.model_registry.download_hf_bundle_to_private_cache",
            side_effect=OSError("offline"),
        ),
        patch("cs2_aim_mistakes.load_model_bundle", return_value=_DummyBundle()),
    ):
        loaded_ver = svc.refresh_and_load_newest()
        assert loaded_ver == "v5"
        assert svc.active_version == "v5"
        assert svc.available_versions == ["v6", "v5"]
