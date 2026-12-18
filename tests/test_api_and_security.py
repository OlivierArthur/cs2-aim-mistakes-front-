"""End-to-end API tests verifying single/batch upload, Chrome extension ingest, and weight isolation."""

from __future__ import annotations

import socket
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from cs2_duel_front.app import STATIC_DIR, create_app
from cs2_duel_front.config import AppConfig


class _FakeModelService:
    """Stub model service simulating backend inference while holding private internal weights."""

    def __init__(self) -> None:
        self._secret_weights = {"ebm_scores": [0.99123, -0.44812], "model_path": "D:/secret/v5/frame_a_ebm.joblib"}
        self.active_version = "v5"
        self.available_versions = ["v5", "v4"]
        self.is_loaded = True
        self.status_message = "Active model v5 ready."
        self.scored_order: list[str] = []

    def refresh_and_load_newest(self, *, check_hf: bool | None = None) -> str:
        return "v5"

    def score_demo_path(self, demo_path: Path, *, progress_cb: Any = None) -> dict[str, Any]:
        assert demo_path.exists()
        self.scored_order.append(demo_path.name)
        is_second = "match2" in demo_path.name or "1-second" in demo_path.name
        mname = "de_inferno" if is_second else "de_mirage"
        if progress_cb is not None:
            progress_cb("Step 2/4 · Parsing 64-tick telemetry...", 32, mname, None)
            progress_cb(f"Step 4/4 · Scoring 20 aim duels on {mname}...", 82, mname, 20)
        return {
            "schema_version": "1.1.0",
            "model_version": "v5",
            "model_type": "ebm",
            "total_engagements": 24,
            "valid_aim_duels": 20,
            "match_meta": {
                "match_id": "1-bbbb" if is_second else "1-aaaa",
                "source": "faceit",
                "map_name": "de_inferno" if is_second else "de_mirage",
                "rounds_parsed": 24,
                "players": [
                    {"steamid64": "76561198000000010", "name": "donk_test"},
                    {"steamid64": "76561198000000020", "name": "enemy_test"},
                ],
            },
            "player_ratings": [
                {
                    "player_steamid": "76561198000000010",
                    "player_name": "donk_test",
                    "n_duels": 20,
                    "duels_won": 14 if is_second else 12,
                    "duels_lost": 6 if is_second else 8,
                    "aim_rating_100": 84.0 if is_second else 76.0,
                    "p_win_vs_benchmark": 0.61,
                    "sum_performance_score": 10.0,
                    "expected_duel_win_rate": 0.50,
                    "actual_duel_win_rate": 0.70 if is_second else 0.60,
                    "overperformance": 0.20 if is_second else 0.10,
                    "duel_wins_above_expected": 4.0 if is_second else 2.0,
                    "mechanical_stats": {
                        "pre_aim_error_deg": 3.1,
                        "flick_lock_error_deg": 1.4,
                        "reaction_onset_ms": 310.0,
                        "counter_strafe_pct": 92.5,
                        "shot_hit_pct": 35.0,
                        "headshot_of_hits_pct": 64.0,
                        "recoil_error_deg": 1.55,
                        "n_duel_shots": 55,
                    },
                    "top_issues": [],
                }
            ],
            "duel_scores": [],
            # Even if engine ever attached internal metadata, public API must drop it
            "aim_rating_calibration": {"secret_anchor": -0.5083},
        }


def _wait_for_job(client: TestClient, job_id: str, timeout_s: float = 5.0) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        resp = client.get(f"/api/jobs/{job_id}")
        assert resp.status_code == 200
        payload = resp.json()
        if payload["status"] in {"completed", "partial_error", "failed"}:
            return payload
        time.sleep(0.05)
    raise TimeoutError(f"Job {job_id} did not finish within {timeout_s}s")


def test_single_and_batch_upload_and_per_match_plus_average_stats(tmp_path: Path) -> None:
    cfg = AppConfig(project_root=tmp_path, check_hf_on_startup=False)
    app = create_app(cfg, model_service=_FakeModelService(), eager_load_model=False)
    client = TestClient(app)

    # 1. Batch upload of 2 demos
    resp = client.post(
        "/api/ingest/upload",
        data={"mode": "batch", "batch_name": "Evening Scrims"},
        files=[
            ("files", ("match1.dem.zst", b"fake-zst-bytes-1", "application/octet-stream")),
            ("files", ("match2.dem.zst", b"fake-zst-bytes-2", "application/octet-stream")),
        ],
    )
    assert resp.status_code == 200
    job = _wait_for_job(client, resp.json()["job_id"])
    assert job["status"] == "completed"
    assert job["completed_count"] == 2
    assert job["progress_pct"] == 100
    assert "Completed 2 matches" in job["current_stage"]
    assert job["elapsed_seconds"] >= 0.0
    assert all(it["progress_pct"] == 100 and "Done" in it["stage_label"] for it in job["items"])

    # Verify favicon.ico returns 200 OK (no 404 in browser / uvicorn console)
    fav = client.get("/favicon.ico")
    assert fav.status_code == 200
    assert len(fav.content) > 100

    batch_resp = client.get(f"/api/batches/{job['batch_id']}")
    assert batch_resp.status_code == 200
    batch = batch_resp.json()
    assert batch["match_count"] == 2
    assert set(batch["maps"]) == {"de_mirage", "de_inferno"}

    # Verify BOTH batch average stats AND per-match stats are returned
    assert len(batch["batch_player_averages"]) == 1
    avg_p = batch["batch_player_averages"][0]
    assert avg_p["player_name"] == "donk_test"
    assert avg_p["matches_played"] == 2
    assert avg_p["total_duels"] == 40
    assert avg_p["duel_weighted_aim_rating_100"] == 80.0
    assert avg_p["total_duel_wins_above_expected"] == 6.0
    assert len(batch["matches"]) == 2
    assert {m["match_meta"]["map_name"] for m in batch["matches"]} == {"de_mirage", "de_inferno"}

    # 2. Chrome Extension single-match upload
    ext_resp = client.post(
        "/api/ingest/upload",
        data={"mode": "chrome_extension", "faceit_match_url": "https://www.faceit.com/en/cs2/room/1-aaaa"},
        files=[("files", ("1-aaaa.dem.zst", b"fake-ext-demo", "application/octet-stream"))],
    )
    assert ext_resp.status_code == 200
    ext_job = _wait_for_job(client, ext_resp.json()["job_id"])
    assert ext_job["status"] == "completed"
    assert ext_job["mode"] == "chrome_extension"


def test_model_weights_and_internal_artifacts_strictly_inaccessible(tmp_path: Path) -> None:
    # Place dummy private model files in `.models_cache` to prove nothing can ever reach them
    private_v5 = tmp_path / ".models_cache" / "versions" / "v5"
    private_v5.mkdir(parents=True)
    (private_v5 / "frame_a_ebm.joblib").write_bytes(b"SECRET_WEIGHTS")
    (private_v5 / "pruning_report.json").write_text('{"secret": true}', encoding="utf-8")

    cfg = AppConfig(project_root=tmp_path, check_hf_on_startup=False)
    app = create_app(cfg, model_service=_FakeModelService(), eager_load_model=False)
    client = TestClient(app)

    # Static directory must contain ONLY UI assets (HTML/CSS/JS), never model binaries
    static_files = [p.name.lower() for p in STATIC_DIR.rglob("*") if p.is_file()]
    assert not any(
        name.endswith((".joblib", ".pkl", ".onnx", ".pt", ".safetensors")) for name in static_files
    )

    # Direct & traversal probes for model weights must be blocked (403 / 404)
    probed_paths = [
        "/frame_a_ebm.joblib",
        "/static/frame_a_ebm.joblib",
        "/models_cache/versions/v5/frame_a_ebm.joblib",
        "/.models_cache/versions/v5/frame_a_ebm.joblib",
        "/api/models/v5/frame_a_ebm.joblib",
        "/api/models/weights",
        "/pruning_report.json",
        "/openapi.json",
        "/docs",
    ]
    for path in probed_paths:
        res = client.get(path)
        assert res.status_code in {403, 404}, f"Unexpected status {res.status_code} for {path}"
        assert b"SECRET_WEIGHTS" not in res.content

    # `/api/status` must expose ONLY version strings, never filesystem paths, tokens, or weights
    st = client.get("/api/status")
    assert st.status_code == 200
    body_text = st.text
    assert st.json()["active_model_version"] == "v5"
    assert "joblib" not in body_text.lower()
    assert "secret" not in body_text.lower()
    assert str(tmp_path) not in body_text

    # SSRF protection on `/api/ingest/faceit` must reject localhost / private network URLs
    ssrf_resp = client.post(
        "/api/ingest/faceit",
        json={
            "faceit_match_id": "1-1234",
            "demo_download_url": "http://127.0.0.1:8765/api/status",
        },
    )
    assert ssrf_resp.status_code == 400


def test_armed_batch_size_env_default_and_override(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.delenv("CS2_ARMED_BATCH_SIZE", raising=False)
    monkeypatch.delenv("ARMED_BATCH_SIZE", raising=False)
    monkeypatch.delenv("BATCH_SIZE", raising=False)

    default_cfg = AppConfig.from_env(project_root=tmp_path)
    assert default_cfg.armed_batch_size == 8

    (tmp_path / ".env").write_text("CS2_ARMED_BATCH_SIZE=4\n", encoding="utf-8")
    override_cfg = AppConfig.from_env(project_root=tmp_path)
    assert override_cfg.armed_batch_size == 4

    app = create_app(override_cfg, model_service=_FakeModelService(), eager_load_model=False)
    client = TestClient(app)
    st = client.get("/api/status")
    assert st.status_code == 200
    assert st.json()["armed_batch_size"] == 4


def test_armed_batch_chronological_queue_wait_and_premature_end(tmp_path: Path) -> None:
    cfg = AppConfig(project_root=tmp_path, check_hf_on_startup=False, armed_batch_size=4)
    fake_svc = _FakeModelService()
    app = create_app(cfg, model_service=fake_svc, eager_load_model=False)
    client = TestClient(app)

    fake_addrinfo = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.0.1", 443))]

    def _fake_requests_get(_url: str, **_kwargs: Any) -> Any:
        resp = MagicMock()
        resp.headers = {"Content-Length": "16"}
        resp.raise_for_status.return_value = None
        resp.iter_content.return_value = [b"fake-demo-bytes!"]
        ctx = MagicMock()
        ctx.__enter__.return_value = resp
        ctx.__exit__.return_value = False
        return ctx

    with (
        patch("cs2_duel_front.jobs.socket.getaddrinfo", return_value=fake_addrinfo),
        patch("cs2_duel_front.jobs.requests.get", side_effect=_fake_requests_get),
    ):
        # 1. Start armed batch using configured default target size (4)
        start_resp = client.post("/api/ingest/armed-batch/start", json={})
        assert start_resp.status_code == 200
        job0 = start_resp.json()
        job_id = job0["job_id"]
        batch_id = job0["batch_id"]
        assert job0["awaiting_more"] is True
        assert job0["target_count"] == 4
        assert job0["total_count"] == 0

        # 2. Enqueue 2 replays chronologically
        enq1 = client.post(
            f"/api/ingest/armed-batch/{job_id}/enqueue",
            json={
                "faceit_match_id": "1-first",
                "demo_download_url": "https://demos.faceit-cdn.net/cs2/1-first.dem.zst",
                "map_name": "de_mirage",
                "team_a_name": "TeamA",
                "team_b_name": "TeamB",
            },
        )
        assert enq1.status_code == 200
        assert enq1.json()["total_count"] == 1
        assert enq1.json()["awaiting_more"] is True

        enq2 = client.post(
            f"/api/ingest/armed-batch/{job_id}/enqueue",
            json={
                "faceit_match_id": "1-second",
                "demo_download_url": "https://demos.faceit-cdn.net/cs2/1-second.dem.zst",
                "map_name": "de_inferno",
                "team_a_name": "TeamA",
                "team_b_name": "TeamC",
            },
        )
        assert enq2.status_code == 200
        assert enq2.json()["total_count"] == 2
        assert enq2.json()["awaiting_more"] is True

        # Event-driven wait endpoint immediately returns updated state when version > since_version
        wait_resp = client.get(f"/api/jobs/{job_id}/wait", params={"since_version": 0, "timeout": 3})
        assert wait_resp.status_code == 200
        assert wait_resp.json()["state_version"] >= 1

        # 3. End batch prematurely at 2/4 replays
        end_resp = client.post(f"/api/ingest/armed-batch/{job_id}/end")
        assert end_resp.status_code == 200
        assert end_resp.json()["awaiting_more"] is False
        assert end_resp.json()["target_count"] == 2

        # Enqueuing a 3rd item after premature end must return 409 Conflict
        closed_enq = client.post(
            f"/api/ingest/armed-batch/{job_id}/enqueue",
            json={
                "faceit_match_id": "1-third",
                "demo_download_url": "https://demos.faceit-cdn.net/cs2/1-third.dem.zst",
            },
        )
        assert closed_enq.status_code == 409

        # Wait via /wait until terminal completion (no blind polling loop!)
        cur = wait_resp.json()
        deadline = time.time() + 5.0
        while cur["status"] not in {"completed", "partial_error", "failed"} and time.time() < deadline:
            r = client.get(
                f"/api/jobs/{job_id}/wait",
                params={"since_version": cur["state_version"], "timeout": 3},
            )
            assert r.status_code == 200
            cur = r.json()

        assert cur["status"] == "completed"
        assert cur["awaiting_more"] is False
        assert cur["completed_count"] == 2
        assert cur["total_count"] == 2
        assert fake_svc.scored_order == ["000_1-first.dem.zst", "001_1-second.dem.zst"]

        # Verify batch contains BOTH player averages and both per-match entries
        b_detail = client.get(f"/api/batches/{batch_id}")
        assert b_detail.status_code == 200
        b_json = b_detail.json()
        assert b_json["match_count"] == 2
        assert len(b_json["batch_player_averages"]) == 1
        assert b_json["batch_player_averages"][0]["total_duels"] == 40
        assert b_json["batch_player_averages"][0]["duel_weighted_aim_rating_100"] == 80.0

        # 4. Starting an armed batch and ending prematurely with 0 replays removes the empty batch
        empty_start = client.post("/api/ingest/armed-batch/start", json={"batch_name": "Cancel Me"})
        assert empty_start.status_code == 200
        empty_jid = empty_start.json()["job_id"]
        empty_bid = empty_start.json()["batch_id"]

        empty_end = client.post(f"/api/ingest/armed-batch/{empty_jid}/end")
        assert empty_end.status_code == 200
        assert empty_end.json()["status"] == "completed"
        assert empty_end.json()["total_count"] == 0
        assert empty_end.json()["awaiting_more"] is False

        all_batches = client.get("/api/batches").json()
        assert all(b["batch_id"] != empty_bid for b in all_batches)
