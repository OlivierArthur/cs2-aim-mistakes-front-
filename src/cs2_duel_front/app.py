"""FastAPI application serving the localhost dashboard and Chrome extension ingestion API.

Security invariant:
- Model weights (`*.joblib`), `metadata.json`, `pruning_report.json`, calibration internals,
  and filesystem paths are strictly isolated on the backend and are NEVER mounted, returned,
  or downloadable through any endpoint.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import anyio
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from cs2_duel_front.config import AppConfig
from cs2_duel_front.jobs import (
    IngestionJobManager,
    build_short_match_label,
    sanitize_demo_filename,
)
from cs2_duel_front.model_registry import IsolatedModelService
from cs2_duel_front.schemas import (
    ArmedBatchEnqueueRequest,
    ArmedBatchStartRequest,
    BatchDetailPublic,
    BatchSummaryPublic,
    FaceitExtensionIngestRequest,
    JobStatusPublic,
    MatchResultPublic,
    ServerStatusPublic,
)
from cs2_duel_front.storage import ResultStore

logger = logging.getLogger(__name__)

STATIC_DIR = (Path(__file__).resolve().parent / "static").resolve()

_FORBIDDEN_MODEL_ARTIFACTS = (
    ".joblib",
    ".pkl",
    ".pickle",
    ".onnx",
    ".pt",
    ".safetensors",
    "pruning_report.json",
    "models_cache",
)


def create_app(
    config: AppConfig | None = None,
    *,
    model_service: IsolatedModelService | None = None,
    eager_load_model: bool = True,
) -> FastAPI:
    """Create a configured FastAPI application bound for localhost operation."""
    cfg = config or AppConfig.from_env()
    svc = model_service or IsolatedModelService(cfg)
    store = ResultStore(cfg.storage_dir)
    jobs = IngestionJobManager(
        model_service=svc,
        store=store,
        temp_upload_dir=cfg.temp_upload_dir,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if eager_load_model and not svc.is_loaded:
            try:
                ver = svc.refresh_and_load_newest()
                logger.info("Loaded newest CS2 duel win prob model bundle: %s", ver)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Startup model auto-load deferred: %s", exc)
        yield

    app = FastAPI(
        title="CS2 Duel Win Prob Dashboard",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    # Allow localhost browser origins and unpacked/packed Chrome extension service workers
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^(https?://(127\.0\.0\.1|localhost)(:\d+)?|chrome-extension://[a-z]{32})$",
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def block_model_weight_paths(request: Request, call_next):
        lower_path = request.url.path.lower()
        if any(token in lower_path for token in _FORBIDDEN_MODEL_ARTIFACTS):
            return JSONResponse(
                status_code=403,
                content={"detail": "Model weights and internal artifacts are not accessible."},
            )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/status", response_model=ServerStatusPublic)
    def get_status() -> ServerStatusPublic:
        n_batches, n_matches = store.counts()
        loaded = svc.is_loaded
        return ServerStatusPublic(
            status="ok" if loaded else "degraded",
            active_model_version=svc.active_version,
            available_versions=svc.available_versions,
            model_loaded=loaded,
            active_jobs=jobs.active_job_count(),
            stored_batches=n_batches,
            stored_matches=n_matches,
            armed_batch_size=cfg.armed_batch_size,
            message=svc.status_message,
        )

    @app.post("/api/models/refresh", response_model=ServerStatusPublic)
    def refresh_newest_model() -> ServerStatusPublic:
        try:
            svc.refresh_and_load_newest(check_hf=True)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return get_status()

    @app.post("/api/ingest/upload", response_model=JobStatusPublic)
    def upload_demos(
        files: Annotated[list[UploadFile], File(...)],
        mode: Annotated[Literal["single", "batch", "chrome_extension"], Form()] = "single",
        batch_name: Annotated[str | None, Form()] = None,
        existing_batch_id: Annotated[str | None, Form()] = None,
        faceit_match_url: Annotated[str | None, Form()] = None,
    ) -> JobStatusPublic:
        if not files:
            raise HTTPException(status_code=400, detail="No demo files uploaded.")
        if mode == "single" and len(files) > 1:
            mode = "batch"

        stage_dir = cfg.temp_upload_dir / f"up_{uuid.uuid4().hex[:12]}"
        stage_dir.mkdir(parents=True, exist_ok=True)
        staged: list[tuple[str, Path]] = []

        try:
            for idx, up in enumerate(files):
                clean_name = sanitize_demo_filename(up.filename or f"match_{idx + 1}.dem")
                dest = stage_dir / f"{idx:03d}_{clean_name}"
                with dest.open("wb") as fout:
                    shutil.copyfileobj(up.file, fout, length=1 << 20)
                staged.append((clean_name, dest))
        except ValueError as exc:
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise HTTPException(status_code=500, detail="Failed staging uploaded demo.") from exc
        finally:
            for up in files:
                try:
                    up.file.close()
                except OSError as exc:
                    logger.debug("Ignored error closing UploadFile: %s", exc)

        try:
            return jobs.submit_staged_files(
                staged_files=staged,
                mode=mode,
                batch_name=batch_name,
                existing_batch_id=existing_batch_id or None,
                faceit_match_url=faceit_match_url or None,
            )
        except ValueError as exc:
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ingest/faceit", response_model=JobStatusPublic)
    def ingest_faceit_match(payload: FaceitExtensionIngestRequest) -> JobStatusPublic:
        display_label = build_short_match_label(
            payload.faceit_match_id,
            map_name=payload.map_name,
            team_a_name=payload.team_a_name,
            team_b_name=payload.team_b_name,
        )

        try:
            return jobs.submit_faceit_url_ingest(
                faceit_match_id=payload.faceit_match_id,
                demo_download_url=payload.demo_download_url,
                faceit_match_url=payload.faceit_match_url,
                display_label=f"FACEIT · {display_label}",
                existing_batch_id=payload.existing_batch_id or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ingest/armed-batch/start", response_model=JobStatusPublic)
    def start_armed_batch(payload: ArmedBatchStartRequest | None = None) -> JobStatusPublic:
        req = payload or ArmedBatchStartRequest()
        target_size = req.target_size if req.target_size is not None else cfg.armed_batch_size
        return jobs.start_armed_batch(
            target_size=target_size,
            batch_name=req.batch_name,
        )

    @app.post("/api/ingest/armed-batch/{job_id}/enqueue", response_model=JobStatusPublic)
    def enqueue_armed_batch_item(
        job_id: str,
        payload: ArmedBatchEnqueueRequest,
    ) -> JobStatusPublic:
        short_label = build_short_match_label(
            payload.faceit_match_id,
            map_name=payload.map_name,
            team_a_name=payload.team_a_name,
            team_b_name=payload.team_b_name,
        )
        try:
            return jobs.enqueue_armed_batch_item(
                job_id,
                faceit_match_id=payload.faceit_match_id,
                demo_download_url=payload.demo_download_url,
                faceit_match_url=payload.faceit_match_url,
                map_name=payload.map_name,
                display_label=short_label,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Armed batch job not found.") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ingest/armed-batch/{job_id}/end", response_model=JobStatusPublic)
    def end_armed_batch_early(job_id: str) -> JobStatusPublic:
        try:
            return jobs.end_armed_batch_early(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Armed batch job not found.") from exc

    @app.get("/api/jobs", response_model=list[JobStatusPublic])
    def list_jobs() -> list[JobStatusPublic]:
        return jobs.list_jobs()

    @app.get("/api/jobs/{job_id}", response_model=JobStatusPublic)
    def get_job(job_id: str) -> JobStatusPublic:
        job = jobs.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return job

    @app.get("/api/jobs/{job_id}/wait", response_model=JobStatusPublic)
    async def wait_for_job(
        job_id: str,
        since_version: int = 0,
        timeout: float = 15.0,
    ) -> JobStatusPublic:
        job = await anyio.to_thread.run_sync(
            lambda: jobs.wait_for_job_update(
                job_id,
                since_version=since_version,
                timeout_s=timeout,
            )
        )
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return job

    @app.get("/api/batches", response_model=list[BatchSummaryPublic])
    def list_batches() -> list[BatchSummaryPublic]:
        return store.list_batches()

    @app.get("/api/batches/{batch_id}", response_model=BatchDetailPublic)
    def get_batch(batch_id: str) -> BatchDetailPublic:
        try:
            detail = store.get_batch_detail(batch_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if detail is None:
            raise HTTPException(status_code=404, detail="Batch not found.")
        return detail

    @app.delete("/api/batches/{batch_id}")
    def delete_batch(batch_id: str) -> dict[str, bool]:
        try:
            deleted = store.delete_batch(batch_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Batch not found.")
        return {"deleted": True}

    @app.get("/api/matches/{record_id}", response_model=MatchResultPublic)
    def get_match(record_id: str) -> MatchResultPublic:
        try:
            match = store.get_match(record_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if match is None:
            raise HTTPException(status_code=404, detail="Match not found.")
        return match

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon() -> FileResponse:
        return FileResponse(STATIC_DIR / "favicon.ico", media_type="image/x-icon")

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app
