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
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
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
_DOWNLOAD_NOTIFY_BYTES = 2 * 1024 * 1024  # throttle condition wakeups to ~2 MB intervals


@dataclass(slots=True)
class _QueuedDownloadItem:
    item_index: int
    filename: str
    display_label: str
    download_url: str
    faceit_match_url: str | None = None


@dataclass(slots=True)
class _ArmedBatchQueue:
    pending_queue: deque[_QueuedDownloadItem] = field(default_factory=deque)
    seen_urls: set[str] = field(default_factory=set)
    worker_scheduled: bool = False
    ended_early: bool = False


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


def format_short_map_name(map_name: str | None) -> str | None:
    if not map_name:
        return None
    cleaned = map_name.strip()
    if not cleaned or cleaned.lower() == "unknown":
        return None
    if cleaned.lower().startswith(("de_", "cs_")):
        cleaned = cleaned[3:]
    return cleaned.replace("_", " ").title()


def build_short_match_label(
    faceit_match_id: str,
    *,
    map_name: str | None = None,
    team_a_name: str | None = None,
    team_b_name: str | None = None,
) -> str:
    parts: list[str] = []
    short_map = format_short_map_name(map_name)
    if short_map:
        parts.append(short_map)
    if team_a_name and team_b_name:
        parts.append(f"{team_a_name} vs {team_b_name}")
    if parts:
        return " · ".join(parts)
    mid = faceit_match_id.strip()
    return f"Match {mid[:10]}" if len(mid) > 10 else mid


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
        self._cond = threading.Condition(self._lock)
        self._jobs: dict[str, JobStatusPublic] = {}
        self._job_timing: dict[str, tuple[float, float | None]] = {}
        self._armed_queues: dict[str, _ArmedBatchQueue] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cs2-demo-worker")
        self._supports_progress_cb = "progress_cb" in inspect.signature(
            self._model_service.score_demo_path
        ).parameters

    def _bump_version_locked(self, job: JobStatusPublic) -> None:
        job.state_version += 1
        self._cond.notify_all()

    def _snapshot_job(self, job: JobStatusPublic) -> JobStatusPublic:
        snap = job.model_copy(deep=True)
        timing = self._job_timing.get(job.job_id)
        if timing is not None:
            start_m, end_m = timing
            now_m = end_m if end_m is not None else time.monotonic()
            snap.elapsed_seconds = round(max(0.0, now_m - start_m), 1)
        return snap

    def _recompute_overall_progress_locked(self, job: JobStatusPublic) -> None:
        if job.awaiting_more:
            denom = max(len(job.items), job.target_count or 0, 1)
        else:
            denom = max(len(job.items), 1)
        if not job.items:
            job.progress_pct = 0
            return
        total = sum(max(0, min(100, it.progress_pct)) for it in job.items)
        job.progress_pct = round(total / denom)

    def _finalize_armed_job_locked(self, job_id: str) -> None:
        j = self._jobs[job_id]
        j.finished_at_utc = datetime.now(UTC).isoformat()
        start_m, _ = self._job_timing.get(job_id, (time.monotonic(), None))
        end_m = time.monotonic()
        self._job_timing[job_id] = (start_m, end_m)
        elapsed = round(max(0.0, end_m - start_m), 1)

        successes = sum(1 for it in j.items if it.status == "done")
        errors = sum(1 for it in j.items if it.status == "error")
        total = len(j.items)
        j.completed_count = successes
        j.total_count = total

        qstate = self._armed_queues.get(job_id)
        early_note = " (ended early)" if qstate and qstate.ended_early else ""

        if total == 0:
            j.status = "completed"
            j.progress_pct = 100
            j.current_stage = "Armed batch cancelled (0 replays downloaded)."
        elif errors == 0:
            j.status = "completed"
            j.progress_pct = 100
            j.current_stage = (
                f"Completed {successes} match{'es' if successes != 1 else ''}"
                f"{early_note} in {elapsed:.1f}s"
            )
            logger.info("[CS2] %s", j.current_stage)
        elif successes > 0:
            j.status = "partial_error"
            j.progress_pct = 100
            j.error = f"{errors} of {total} demo(s) failed to parse."
            j.current_stage = f"{j.error}{early_note}"
        else:
            j.status = "failed"
            j.progress_pct = 100
            j.error = j.items[0].error or "All queued demo files failed analysis."
            j.current_stage = j.error
        self._bump_version_locked(j)

    def active_job_count(self) -> int:
        with self._lock:
            return sum(
                1
                for j in self._jobs.values()
                if j.status in {"queued", "running"} or j.awaiting_more
            )

    def get_job(self, job_id: str) -> JobStatusPublic | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return self._snapshot_job(job) if job is not None else None

    def wait_for_job_update(
        self,
        job_id: str,
        *,
        since_version: int = 0,
        timeout_s: float = 15.0,
    ) -> JobStatusPublic | None:
        """Block until the job's state_version advances past `since_version` or timeout expires."""
        bounded_timeout = min(max(float(timeout_s), 0.2), 25.0)
        with self._cond:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.state_version <= since_version and (
                job.status in {"queued", "running"} or job.awaiting_more
            ):
                self._cond.wait(timeout=bounded_timeout)
            return self._snapshot_job(self._jobs[job_id])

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
            state_version=1,
            awaiting_more=False,
            target_count=len(staged_files),
            model_version=self._model_service.active_version,
            items=[
                JobItemStatus(
                    filename=fname,
                    display_label=fname,
                    status="queued",
                    stage_label="Queued",
                    progress_pct=0,
                )
                for fname, _ in staged_files
            ],
        )
        with self._lock:
            self._jobs[job_id] = job
            self._job_timing[job_id] = (time.monotonic(), None)
            self._cond.notify_all()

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
        existing_batch_id: str | None = None,
    ) -> JobStatusPublic:
        validated_url = validate_external_demo_url(demo_download_url)
        filename = infer_demo_filename_from_url(faceit_match_id, validated_url)
        short_label = display_label or build_short_match_label(faceit_match_id)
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
            state_version=1,
            awaiting_more=False,
            target_count=1,
            model_version=self._model_service.active_version,
            items=[
                JobItemStatus(
                    filename=filename,
                    display_label=short_label,
                    status="queued",
                    stage_label="Queued for download",
                    progress_pct=0,
                    match_id=faceit_match_id,
                )
            ],
        )
        with self._lock:
            self._jobs[job_id] = job
            self._job_timing[job_id] = (time.monotonic(), None)
            self._cond.notify_all()

        self._executor.submit(
            self._run_url_download_and_score_job,
            job_id,
            batch_id,
            filename,
            validated_url,
            faceit_match_url,
        )
        return self.get_job(job_id) or job

    def start_armed_batch(
        self,
        *,
        target_size: int,
        batch_name: str | None = None,
    ) -> JobStatusPublic:
        """Open a new Armed Batch capture session awaiting up to `target_size` replays."""
        target = max(1, min(64, int(target_size)))

        with self._lock:
            open_ids = [jid for jid, j in self._jobs.items() if j.awaiting_more]
        for prev_id in open_ids:
            try:
                self.end_armed_batch_early(prev_id)
            except KeyError:
                continue

        job_id = f"job_{uuid.uuid4().hex[:12]}"
        batch_id = f"batch_{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC).isoformat()
        active_ver = self._model_service.active_version or "latest"
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        resolved_name = (batch_name or "").strip() or f"FACEIT Armed Batch · {stamp}"

        self._store.create_batch(
            batch_id=batch_id,
            name=resolved_name,
            mode="batch",
            model_version=active_ver,
        )

        job = JobStatusPublic(
            job_id=job_id,
            batch_id=batch_id,
            batch_name=resolved_name,
            mode="batch",
            status="queued",
            created_at_utc=now,
            current_stage=f"Armed for batch download (0/{target} replays queued)",
            progress_pct=0,
            completed_count=0,
            total_count=0,
            state_version=1,
            awaiting_more=True,
            target_count=target,
            model_version=self._model_service.active_version,
            items=[],
        )
        with self._lock:
            self._jobs[job_id] = job
            self._job_timing[job_id] = (time.monotonic(), None)
            self._armed_queues[job_id] = _ArmedBatchQueue()
            self._cond.notify_all()
            return self._snapshot_job(job)

    def enqueue_armed_batch_item(
        self,
        job_id: str,
        *,
        faceit_match_id: str,
        demo_download_url: str,
        faceit_match_url: str | None = None,
        map_name: str | None = None,
        display_label: str | None = None,
    ) -> JobStatusPublic:
        """Append a downloaded FACEIT replay URL to an open Armed Batch queue in FIFO order."""
        validated_url = validate_external_demo_url(demo_download_url)

        with self._lock:
            job = self._jobs.get(job_id)
            qstate = self._armed_queues.get(job_id)
            if job is None or qstate is None:
                raise KeyError(job_id)
            if not job.awaiting_more:
                raise RuntimeError("Armed batch is already closed.")

            if validated_url in qstate.seen_urls:
                return self._snapshot_job(job)
            qstate.seen_urls.add(validated_url)

            idx = len(job.items)
            seq = idx + 1
            filename = infer_demo_filename_from_url(faceit_match_id, validated_url)
            short_label = (display_label or "").strip() or build_short_match_label(
                faceit_match_id, map_name=map_name
            )

            job.items.append(
                JobItemStatus(
                    filename=filename,
                    display_label=short_label,
                    status="queued",
                    stage_label=f"Queued (#{seq})",
                    progress_pct=0,
                    match_id=faceit_match_id,
                    map_name=map_name,
                )
            )
            job.total_count = len(job.items)
            qstate.pending_queue.append(
                _QueuedDownloadItem(
                    item_index=idx,
                    filename=filename,
                    display_label=short_label,
                    download_url=validated_url,
                    faceit_match_url=faceit_match_url,
                )
            )

            target = job.target_count or len(job.items)
            if len(job.items) >= target:
                job.awaiting_more = False

            if not qstate.worker_scheduled:
                qstate.worker_scheduled = True
                job.current_stage = f"Queued #{seq}/{target} ({short_label}) — starting worker..."
                self._recompute_overall_progress_locked(job)
                self._bump_version_locked(job)
                self._executor.submit(self._drain_armed_batch_queue_chronologically, job_id)
            else:
                self._recompute_overall_progress_locked(job)
                self._bump_version_locked(job)

            logger.info("[CS2] Armed batch queued #%d/%d: %s", seq, target, short_label)
            return self._snapshot_job(job)

    def end_armed_batch_early(self, job_id: str) -> JobStatusPublic:
        """Close an open Armed Batch session so no further downloads are awaited."""
        with self._lock:
            job = self._jobs.get(job_id)
            qstate = self._armed_queues.get(job_id)
            if job is None or qstate is None:
                raise KeyError(job_id)

            if not job.awaiting_more and job.status in {"completed", "partial_error", "failed"}:
                return self._snapshot_job(job)

            job.awaiting_more = False
            qstate.ended_early = True
            job.target_count = len(job.items)

            if len(job.items) == 0:
                self._store.delete_batch(job.batch_id)
                self._finalize_armed_job_locked(job_id)
                return self._snapshot_job(job)

            if not qstate.worker_scheduled:
                self._finalize_armed_job_locked(job_id)
                return self._snapshot_job(job)

            self._recompute_overall_progress_locked(job)
            job.current_stage = (
                f"Batch ended early at {len(job.items)} replay"
                f"{'s' if len(job.items) != 1 else ''} — finishing queue..."
            )
            self._bump_version_locked(job)
            logger.info("[CS2] %s", job.current_stage)
            return self._snapshot_job(job)

    def _download_demo_to_path(
        self,
        *,
        job_id: str,
        item_idx: int,
        prefix: str,
        download_url: str,
        dest_path: Path,
    ) -> bool:
        """Stream a FACEIT demo archive to `dest_path` without holding `self._lock`."""
        with self._lock:
            job = self._jobs[job_id]
            job.status = "running"
            if job.started_at_utc is None:
                job.started_at_utc = datetime.now(UTC).isoformat()
            item = job.items[item_idx]
            item.status = "downloading"
            item.stage_label = "Connecting to FACEIT CDN..."
            item.progress_pct = 2
            job.current_stage = f"{prefix}Connecting to FACEIT demo CDN..."
            self._recompute_overall_progress_locked(job)
            self._bump_version_locked(job)

        logger.info("[CS2] %sDownloading FACEIT demo %s ...", prefix, dest_path.name)
        try:
            with requests.get(download_url, stream=True, timeout=(15, 300)) as resp:
                resp.raise_for_status()
                total_bytes = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                last_notified_bytes = 0
                with dest_path.open("wb") as fout:
                    for chunk in resp.iter_content(chunk_size=1 << 20):
                        if not chunk:
                            continue
                        fout.write(chunk)
                        downloaded += len(chunk)
                        if (
                            downloaded - last_notified_bytes < _DOWNLOAD_NOTIFY_BYTES
                            and (total_bytes <= 0 or downloaded < total_bytes)
                        ):
                            continue
                        last_notified_bytes = downloaded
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
                            j.current_stage = f"{prefix}{label}"
                            j.items[item_idx].stage_label = label
                            j.items[item_idx].progress_pct = dl_pct
                            self._recompute_overall_progress_locked(j)
                            self._bump_version_locked(j)
            return True
        except (requests.RequestException, OSError) as exc:
            err_msg = f"Failed to download demo archive: {type(exc).__name__}"
            with self._lock:
                j = self._jobs[job_id]
                j.items[item_idx].status = "error"
                j.items[item_idx].progress_pct = 100
                j.items[item_idx].stage_label = err_msg
                j.items[item_idx].error = err_msg
                j.current_stage = f"{prefix}{err_msg}"
                self._recompute_overall_progress_locked(j)
                self._bump_version_locked(j)
            self._cleanup_path(dest_path)
            return False

    def _score_and_persist_item(
        self,
        *,
        job_id: str,
        batch_id: str,
        item_idx: int,
        prefix: str,
        orig_name: str,
        file_path: Path,
        upload_source: Literal["web_single", "web_batch", "chrome_extension"],
        faceit_match_url: str | None,
    ) -> bool:
        """Analyze one demo file, store sanitized result, and clean up temp storage."""
        with self._lock:
            j = self._jobs[job_id]
            j.items[item_idx].status = "analyzing"
            j.items[item_idx].stage_label = "Starting analysis..."
            j.items[item_idx].progress_pct = max(j.items[item_idx].progress_pct, 8)
            short_name = j.items[item_idx].display_label or orig_name
            j.current_stage = f"{prefix}Starting analysis of {short_name}..."
            self._recompute_overall_progress_locked(j)
            self._bump_version_locked(j)

        def _on_stage(
            stage_label: str,
            pct: int,
            map_name: str | None,
            valid_duels: int | None,
        ) -> None:
            with self._lock:
                jj = self._jobs[job_id]
                item = jj.items[item_idx]
                item.stage_label = stage_label
                item.progress_pct = pct
                if map_name:
                    item.map_name = map_name
                if valid_duels is not None:
                    item.valid_duels = valid_duels
                jj.current_stage = f"{prefix}{stage_label}"
                self._recompute_overall_progress_locked(jj)
                self._bump_version_locked(jj)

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
            short_map = format_short_map_name(sanitized.match_meta.map_name)
            with self._lock:
                j = self._jobs[job_id]
                j.completed_count = sum(1 for it in j.items if it.status == "done") + 1
                j.model_version = sanitized.model_version
                item = j.items[item_idx]
                item.status = "done"
                item.progress_pct = 100
                item.stage_label = (
                    f"Done · {short_map or sanitized.match_meta.map_name} "
                    f"({sanitized.valid_aim_duels} duels)"
                )
                item.record_id = record_id
                item.match_id = sanitized.match_meta.match_id
                item.map_name = sanitized.match_meta.map_name
                item.valid_duels = sanitized.valid_aim_duels
                self._recompute_overall_progress_locked(j)
                self._bump_version_locked(j)
            return True
        except Exception as exc:  # any parser/model failure must mark the item as error
            logger.exception("Demo analysis failed for %s", orig_name)
            safe_err = f"{type(exc).__name__}: {str(exc)[:180]}"
            with self._lock:
                j = self._jobs[job_id]
                j.items[item_idx].status = "error"
                j.items[item_idx].progress_pct = 100
                j.items[item_idx].stage_label = f"Failed ({type(exc).__name__})"
                j.items[item_idx].error = safe_err
                j.current_stage = f"{prefix}Failed: {type(exc).__name__}"
                self._recompute_overall_progress_locked(j)
                self._bump_version_locked(j)
            return False
        finally:
            self._cleanup_path(file_path)
            if file_path.parent != self._temp_dir:
                self._cleanup_dir(file_path.parent)

    def _drain_armed_batch_queue_chronologically(self, job_id: str) -> None:
        """Chronological FIFO worker: drains queued items one by one and exits when empty."""
        job_dir = self._temp_dir / job_id
        while True:
            with self._lock:
                job = self._jobs[job_id]
                qstate = self._armed_queues[job_id]
                if qstate.pending_queue:
                    qitem = qstate.pending_queue.popleft()
                    job.status = "running"
                    if job.started_at_utc is None:
                        job.started_at_utc = datetime.now(UTC).isoformat()
                    denom = max(len(job.items), job.target_count or 0, 1)
                    prefix = f"[{qitem.item_index + 1}/{denom}] "
                    batch_id = job.batch_id
                    self._bump_version_locked(job)
                else:
                    qstate.worker_scheduled = False
                    if not job.awaiting_more:
                        self._finalize_armed_job_locked(job_id)
                    else:
                        job.status = "queued"
                        done_n = sum(1 for it in job.items if it.status in {"done", "error"})
                        tgt = job.target_count or len(job.items)
                        job.current_stage = (
                            f"Processed {done_n}/{tgt} — awaiting next FACEIT download..."
                        )
                        self._recompute_overall_progress_locked(job)
                        self._bump_version_locked(job)
                    return

            job_dir.mkdir(parents=True, exist_ok=True)
            dest_path = job_dir / f"{qitem.item_index:03d}_{qitem.filename}"
            downloaded = self._download_demo_to_path(
                job_id=job_id,
                item_idx=qitem.item_index,
                prefix=prefix,
                download_url=qitem.download_url,
                dest_path=dest_path,
            )
            if downloaded:
                self._score_and_persist_item(
                    job_id=job_id,
                    batch_id=batch_id,
                    item_idx=qitem.item_index,
                    prefix=prefix,
                    orig_name=qitem.filename,
                    file_path=dest_path,
                    upload_source="chrome_extension",
                    faceit_match_url=qitem.faceit_match_url,
                )
            else:
                self._cleanup_dir(job_dir)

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

        ok = self._download_demo_to_path(
            job_id=job_id,
            item_idx=0,
            prefix="",
            download_url=download_url,
            dest_path=dest_path,
        )
        if not ok:
            with self._lock:
                j = self._jobs[job_id]
                j.status = "failed"
                j.error = j.items[0].error
                j.finished_at_utc = datetime.now(UTC).isoformat()
                start_m, _ = self._job_timing.get(job_id, (time.monotonic(), None))
                self._job_timing[job_id] = (start_m, time.monotonic())
                self._bump_version_locked(j)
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
            self._bump_version_locked(job)

        successes = 0
        errors = 0

        for idx, (orig_name, file_path) in enumerate(staged_files):
            prefix = f"[{idx + 1}/{total_files}] " if total_files > 1 else ""
            ok = self._score_and_persist_item(
                job_id=job_id,
                batch_id=batch_id,
                item_idx=idx,
                prefix=prefix,
                orig_name=orig_name,
                file_path=file_path,
                upload_source=upload_source,
                faceit_match_url=faceit_match_url,
            )
            if ok:
                successes += 1
            else:
                errors += 1

        with self._lock:
            j = self._jobs[job_id]
            j.finished_at_utc = datetime.now(UTC).isoformat()
            start_m, _ = self._job_timing.get(job_id, (time.monotonic(), None))
            end_m = time.monotonic()
            self._job_timing[job_id] = (start_m, end_m)
            elapsed = round(max(0.0, end_m - start_m), 1)
            j.completed_count = successes

            if errors == 0:
                j.status = "completed"
                j.progress_pct = 100
                j.current_stage = (
                    f"Completed {successes} match{'es' if successes != 1 else ''} in {elapsed:.1f}s"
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
            self._bump_version_locked(j)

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
