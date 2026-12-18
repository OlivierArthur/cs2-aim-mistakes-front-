"""Background demo processing queue for single-match, batch drag-and-drop, and Chrome extension."""

from __future__ import annotations

import inspect
import ipaddress
import logging
import re
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import requests

from cs2_duel_front.batch_aggregator import sanitize_engine_match_output
from cs2_duel_front.model_registry import IsolatedModelService
from cs2_duel_front.schemas import JobItemStatus, JobStatusPublic
from cs2_duel_front.storage import ResultStore

logger = logging.getLogger(__name__)

ALLOWED_DEMO_SUFFIXES = (".dem", ".dem.zst", ".dem.gz", ".dem.bz2", ".zip")
_UNSAFE_FILENAME_CHARS_RE = re.compile(r"[^a-zA-Z0-9._()-]+")


def sanitize_demo_filename(filename: str) -> str:
    """Sanitize uploaded demo filename and verify extension."""
    base = Path(filename or "match.dem").name.strip()
    clean = _UNSAFE_FILENAME_CHARS_RE.sub("_", base)
    lower = clean.lower()
    if not any(lower.endswith(ext) for ext in ALLOWED_DEMO_SUFFIXES):
        raise ValueError(
            f"Unsupported demo file '{base}'. Expected one of: {', '.join(ALLOWED_DEMO_SUFFIXES)}"
        )
    return clean


def validate_external_demo_url(url: str) -> str:
    """Validate that a demo download URL uses HTTPS and does not target private/local hosts."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        raise ValueError("Demo download URL must use https://")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname in {"localhost", "0.0.0.0"} or hostname.endswith(".local"):
        raise ValueError("Demo download URL cannot target a local hostname.")

    try:
        ip_obj = ipaddress.ip_address(hostname)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
        ):
            raise ValueError("Demo download URL cannot target a private IP address.")
    except ValueError as exc:
        if "cannot target" in str(exc):
            raise
        try:
            infos = socket.getaddrinfo(hostname, 443, proto=socket.IPPROTO_TCP)
            for info in infos:
                addr_str = info[4][0]
                resolved_ip = ipaddress.ip_address(addr_str)
                if (
                    resolved_ip.is_private
                    or resolved_ip.is_loopback
                    or resolved_ip.is_link_local
                    or resolved_ip.is_reserved
                ):
                    raise ValueError("Demo download URL resolved to a non-public IP address.")
        except socket.gaierror as dns_exc:
            raise ValueError(f"Could not resolve demo CDN host '{hostname}'.") from dns_exc

    return url.strip()


def infer_demo_filename_from_url(faceit_match_id: str, url: str) -> str:
    """Construct a clean `.dem.zst` / `.dem` filename keeping the FACEIT match UUID intact."""
    parsed_path = Path(urlparse(url).path).name.lower()
    ext = ".dem.zst"
    for cand in (".dem.zst", ".dem.gz", ".dem.bz2", ".zip", ".dem"):
        if parsed_path.endswith(cand):
            ext = cand
            break
    safe_mid = _UNSAFE_FILENAME_CHARS_RE.sub("_", faceit_match_id.strip()) or "faceit_match"
    return f"{safe_mid}{ext}"


class IngestionJobManager:
    """Sequential background worker scoring uploaded single/batch demos and FACEIT URLs."""

    def __init__(
        self,
        *,
        model_service: IsolatedModelService,
        store: ResultStore,
        temp_upload_dir: Path,
    ) -> None:
        self._model_service = model_service
        self._store = store
        self._temp_dir = Path(temp_upload_dir).resolve()
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: dict[str, JobStatusPublic] = {}
        self._job_timing: dict[str, tuple[float, float | None]] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cs2-demo-worker")
        self._supports_progress_cb = "progress_cb" in inspect.signature(
            self._model_service.score_demo_path
        ).parameters

    def _snapshot_job(self, job: JobStatusPublic) -> JobStatusPublic:
        snap = job.model_copy(deep=True)
        timing = self._job_timing.get(job.job_id)
        if timing is not None:
            start_m, end_m = timing
            now_m = end_m if end_m is not None else time.monotonic()
            snap.elapsed_seconds = round(max(0.0, now_m - start_m), 1)
        return snap

    def _recompute_overall_progress_locked(self, job: JobStatusPublic) -> None:
        if not job.items:
            job.progress_pct = 0
            return
        total = sum(max(0, min(100, it.progress_pct)) for it in job.items)
        job.progress_pct = round(total / len(job.items))

    def active_job_count(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.status in {"queued", "running"})

    def get_job(self, job_id: str) -> JobStatusPublic | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return self._snapshot_job(job) if job is not None else None

    def list_jobs(self, limit: int = 20) -> list[JobStatusPublic]:
        with self._lock:
            items = sorted(self._jobs.values(), key=lambda j: j.created_at_utc, reverse=True)
            return [self._snapshot_job(j) for j in items[:limit]]

    def submit_staged_files(
        self,
        *,
        staged_files: list[tuple[str, Path]],
        mode: Literal["single", "batch", "chrome_extension"],
        batch_name: str | None = None,
        existing_batch_id: str | None = None,
        faceit_match_url: str | None = None,
    ) -> JobStatusPublic:
        if not staged_files:
            raise ValueError("At least one demo file is required.")

        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC).isoformat()
        active_ver = self._model_service.active_version or "latest"

        if existing_batch_id:
            existing = self._store.get_batch_detail(existing_batch_id)
            if existing is None:
                raise ValueError(f"Batch '{existing_batch_id}' does not exist.")
            batch_id = existing.batch_id
            resolved_name = existing.name
        else:
            batch_id = f"batch_{uuid.uuid4().hex[:12]}"
            if batch_name and batch_name.strip():
                resolved_name = batch_name.strip()
            elif len(staged_files) == 1:
                resolved_name = staged_files[0][0]
            else:
                stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
                resolved_name = f"Batch ({len(staged_files)} matches · {stamp})"
            self._store.create_batch(
                batch_id=batch_id,
                name=resolved_name,
                mode=mode,
                model_version=active_ver,
            )

        job = JobStatusPublic(
            job_id=job_id,
            batch_id=batch_id,
            batch_name=resolved_name,
            mode=mode,
            status="queued",
            created_at_utc=now,
            current_stage=f"Queued ({len(staged_files)} demo{'s' if len(staged_files) > 1 else ''})",
            progress_pct=0,
            completed_count=0,
            total_count=len(staged_files),
            model_version=self._model_service.active_version,
            items=[
                JobItemStatus(filename=fname, status="queued", stage_label="Queued", progress_pct=0)
                for fname, _ in staged_files
            ],
        )
        with self._lock:
            self._jobs[job_id] = job
            self._job_timing[job_id] = (time.monotonic(), None)

        upload_source: Literal["web_single", "web_batch", "chrome_extension"] = (
            "chrome_extension"
            if mode == "chrome_extension"
            else ("web_batch" if mode == "batch" or len(staged_files) > 1 else "web_single")
        )
        self._executor.submit(
            self._run_staged_files_job,
            job_id,
            batch_id,
            staged_files,
            upload_source,
            faceit_match_url,
        )
        return self.get_job(job_id) or job

    def submit_faceit_url_ingest(
        self,
        *,
        faceit_match_id: str,
        demo_download_url: str,
        faceit_match_url: str | None = None,
        display_label: str | None = None,
    ) -> JobStatusPublic:
        validated_url = validate_external_demo_url(demo_download_url)
        filename = infer_demo_filename_from_url(faceit_match_id, validated_url)
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        batch_id = f"batch_{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC).isoformat()
        active_ver = self._model_service.active_version or "latest"
        resolved_name = (display_label or "").strip() or f"FACEIT · {faceit_match_id}"

        self._store.create_batch(
            batch_id=batch_id,
            name=resolved_name,
            mode="chrome_extension",
            model_version=active_ver,
        )
        job = JobStatusPublic(
            job_id=job_id,
            batch_id=batch_id,
            batch_name=resolved_name,
            mode="chrome_extension",
            status="queued",
            created_at_utc=now,
            current_stage="Queued for FACEIT CDN download...",
            progress_pct=0,
            completed_count=0,
            total_count=1,
            model_version=self._model_service.active_version,
            items=[
                JobItemStatus(
                    filename=filename,
                    status="queued",
                    stage_label="Queued for download",
                    progress_pct=0,
                )
            ],
        )
        with self._lock:
            self._jobs[job_id] = job
            self._job_timing[job_id] = (time.monotonic(), None)

        self._executor.submit(
            self._run_url_download_and_score_job,
            job_id,
            batch_id,
            filename,
            validated_url,
            faceit_match_url,
        )
        return self.get_job(job_id) or job

    def _run_url_download_and_score_job(
        self,
        job_id: str,
        batch_id: str,
        filename: str,
        download_url: str,
        faceit_match_url: str | None,
    ) -> None:
        job_dir = self._temp_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        dest_path = job_dir / filename

        with self._lock:
            job = self._jobs[job_id]
            job.status = "running"
            job.started_at_utc = datetime.now(UTC).isoformat()
            job.current_stage = "Connecting to FACEIT demo CDN..."
            job.items[0].status = "downloading"
            job.items[0].stage_label = "Connecting to FACEIT CDN..."
            job.items[0].progress_pct = 2
            self._recompute_overall_progress_locked(job)

        logger.info("[CS2] Downloading FACEIT demo %s ...", filename)
        try:
            with requests.get(download_url, stream=True, timeout=(15, 300)) as resp:
                resp.raise_for_status()
                total_bytes = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                with dest_path.open("wb") as fout:
                    for chunk in resp.iter_content(chunk_size=1 << 20):
                        if chunk:
                            fout.write(chunk)
                            downloaded += len(chunk)
                            mb_done = downloaded / (1024 * 1024)
                            if total_bytes > 0:
                                mb_tot = total_bytes / (1024 * 1024)
                                dl_pct = min(10, max(2, int((downloaded / total_bytes) * 10)))
                                label = f"Downloading demo ({mb_done:.0f} / {mb_tot:.0f} MB)..."
                            else:
                                dl_pct = 6
                                label = f"Downloading demo ({mb_done:.0f} MB)..."
                            with self._lock:
                                j = self._jobs[job_id]
                                j.current_stage = label
                                j.items[0].stage_label = label
                                j.items[0].progress_pct = dl_pct
                                self._recompute_overall_progress_locked(j)
        except (requests.RequestException, OSError) as exc:
            err_msg = f"Failed to download demo archive: {type(exc).__name__}"
            with self._lock:
                job = self._jobs[job_id]
                job.items[0].status = "error"
                job.items[0].stage_label = err_msg
                job.items[0].error = err_msg
                job.status = "failed"
                job.current_stage = err_msg
                job.finished_at_utc = datetime.now(UTC).isoformat()
                job.error = err_msg
                start_m, _ = self._job_timing.get(job_id, (time.monotonic(), None))
                self._job_timing[job_id] = (start_m, time.monotonic())
            self._cleanup_path(dest_path)
            self._cleanup_dir(job_dir)
            return

        self._run_staged_files_job(
            job_id,
            batch_id,
            [(filename, dest_path)],
            "chrome_extension",
            faceit_match_url,
        )

    def _run_staged_files_job(
        self,
        job_id: str,
        batch_id: str,
        staged_files: list[tuple[str, Path]],
        upload_source: Literal["web_single", "web_batch", "chrome_extension"],
        faceit_match_url: str | None,
    ) -> None:
        total_files = len(staged_files)
        with self._lock:
            job = self._jobs[job_id]
            job.status = "running"
            if job.started_at_utc is None:
                job.started_at_utc = datetime.now(UTC).isoformat()
            self._job_timing[job_id] = (self._job_timing[job_id][0], None)

        successes = 0
        errors = 0

        for idx, (orig_name, file_path) in enumerate(staged_files):
            prefix = f"[{idx + 1}/{total_files}] " if total_files > 1 else ""
            with self._lock:
                j = self._jobs[job_id]
                j.items[idx].status = "analyzing"
                j.items[idx].stage_label = "Starting analysis..."
                j.items[idx].progress_pct = max(j.items[idx].progress_pct, 8)
                j.current_stage = f"{prefix}Starting analysis of {orig_name}..."
                self._recompute_overall_progress_locked(j)

            def _on_stage(
                stage_label: str,
                pct: int,
                map_name: str | None,
                valid_duels: int | None,
                _idx: int = idx,
                _prefix: str = prefix,
            ) -> None:
                with self._lock:
                    jj = self._jobs[job_id]
                    item = jj.items[_idx]
                    item.stage_label = stage_label
                    item.progress_pct = pct
                    if map_name:
                        item.map_name = map_name
                    if valid_duels is not None:
                        item.valid_duels = valid_duels
                    jj.current_stage = f"{_prefix}{stage_label}"
                    self._recompute_overall_progress_locked(jj)

            try:
                if self._supports_progress_cb:
                    raw_scored = self._model_service.score_demo_path(
                        file_path, progress_cb=_on_stage
                    )
                else:
                    raw_scored = self._model_service.score_demo_path(file_path)
                record_id = f"match_{uuid.uuid4().hex[:12]}"
                sanitized = sanitize_engine_match_output(
                    raw_scored,
                    record_id=record_id,
                    batch_id=batch_id,
                    original_filename=orig_name,
                    upload_source=upload_source,
                    faceit_match_url=faceit_match_url,
                )
                self._store.save_match_to_batch(sanitized)
                successes += 1
                with self._lock:
                    j = self._jobs[job_id]
                    j.completed_count = successes
                    j.model_version = sanitized.model_version
                    j.items[idx].status = "done"
                    j.items[idx].progress_pct = 100
                    j.items[idx].stage_label = (
                        f"Done · {sanitized.match_meta.map_name} ({sanitized.valid_aim_duels} duels)"
                    )
                    j.items[idx].record_id = record_id
                    j.items[idx].match_id = sanitized.match_meta.match_id
                    j.items[idx].map_name = sanitized.match_meta.map_name
                    j.items[idx].valid_duels = sanitized.valid_aim_duels
                    self._recompute_overall_progress_locked(j)
            except Exception as exc:  # any parser/model failure must mark the item as error
                errors += 1
                logger.exception("Demo analysis failed for %s", orig_name)
                safe_err = f"{type(exc).__name__}: {str(exc)[:180]}"
                with self._lock:
                    j = self._jobs[job_id]
                    j.items[idx].status = "error"
                    j.items[idx].progress_pct = 100
                    j.items[idx].stage_label = f"Failed ({type(exc).__name__})"
                    j.items[idx].error = safe_err
                    self._recompute_overall_progress_locked(j)
            finally:
                self._cleanup_path(file_path)
                if file_path.parent != self._temp_dir:
                    self._cleanup_dir(file_path.parent)

        with self._lock:
            j = self._jobs[job_id]
            j.finished_at_utc = datetime.now(UTC).isoformat()
            start_m, _ = self._job_timing.get(job_id, (time.monotonic(), None))
            end_m = time.monotonic()
            self._job_timing[job_id] = (start_m, end_m)
            elapsed = round(max(0.0, end_m - start_m), 1)

            if errors == 0:
                j.status = "completed"
                j.progress_pct = 100
                j.current_stage = (
                    f"Completed {successes} match{'es' if successes > 1 else ''} in {elapsed:.1f}s"
                )
                logger.info("[CS2] %s", j.current_stage)
            elif successes > 0:
                j.status = "partial_error"
                j.error = f"{errors} of {len(staged_files)} demo(s) failed to parse."
                j.current_stage = j.error
            else:
                j.status = "failed"
                j.error = j.items[0].error or "All uploaded demo files failed analysis."
                j.current_stage = j.error

    @staticmethod
    def _cleanup_path(p: Path) -> None:
        try:
            if p.is_file():
                p.unlink()
        except OSError:
            pass

    @staticmethod
    def _cleanup_dir(d: Path) -> None:
        try:
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
