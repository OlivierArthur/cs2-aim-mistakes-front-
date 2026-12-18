"""Persistent local JSON store for sanitized match and batch dashboard records."""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from cs2_duel_front.batch_aggregator import aggregate_batch_player_stats
from cs2_duel_front.schemas import (
    BatchDetailPublic,
    BatchSummaryPublic,
    MatchResultPublic,
)

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")


def _validate_id(identifier: str) -> str:
    clean = identifier.strip()
    if not _SAFE_ID_RE.match(clean):
        raise ValueError(f"Invalid record identifier: {identifier!r}")
    return clean


class ResultStore:
    """Thread-safe local persistence for batches and sanitized per-match results."""

    def __init__(self, storage_dir: Path) -> None:
        self._root = Path(storage_dir).resolve()
        self._batches_dir = self._root / "batches"
        self._matches_dir = self._root / "matches"
        self._lock = threading.RLock()
        self._batches_dir.mkdir(parents=True, exist_ok=True)
        self._matches_dir.mkdir(parents=True, exist_ok=True)

    def create_batch(
        self,
        *,
        batch_id: str,
        name: str,
        mode: Literal["single", "batch", "chrome_extension"],
        model_version: str,
    ) -> BatchSummaryPublic:
        bid = _validate_id(batch_id)
        now = datetime.now(UTC).isoformat()
        payload = {
            "batch_id": bid,
            "name": name.strip() or f"Batch {bid[:8]}",
            "mode": mode,
            "created_at_utc": now,
            "model_version": model_version,
            "match_record_ids": [],
        }
        with self._lock:
            self._write_json_atomic(self._batches_dir / f"{bid}.json", payload)
        return BatchSummaryPublic(
            batch_id=bid,
            name=payload["name"],
            mode=mode,
            created_at_utc=now,
            model_version=model_version,
            match_count=0,
            total_valid_duels=0,
            maps=[],
        )

    def save_match_to_batch(self, match: MatchResultPublic) -> None:
        rid = _validate_id(match.record_id)
        bid = _validate_id(match.batch_id)
        with self._lock:
            self._write_json_atomic(
                self._matches_dir / f"{rid}.json",
                match.model_dump(mode="json"),
            )
            bpath = self._batches_dir / f"{bid}.json"
            if bpath.is_file():
                bdata = json.loads(bpath.read_text(encoding="utf-8"))
            else:
                bdata = {
                    "batch_id": bid,
                    "name": match.match_meta.demo_filename or f"Match {rid[:8]}",
                    "mode": "single",
                    "created_at_utc": match.created_at_utc,
                    "model_version": match.model_version,
                    "match_record_ids": [],
                }
            rec_ids: list[str] = list(bdata.get("match_record_ids") or [])
            if rid not in rec_ids:
                rec_ids.append(rid)
            bdata["match_record_ids"] = rec_ids
            bdata["model_version"] = match.model_version
            if len(rec_ids) > 1 and bdata.get("mode") == "single":
                bdata["mode"] = "batch"
            self._write_json_atomic(bpath, bdata)

    def get_match(self, record_id: str) -> MatchResultPublic | None:
        rid = _validate_id(record_id)
        mpath = self._matches_dir / f"{rid}.json"
        with self._lock:
            if not mpath.is_file():
                return None
            data = json.loads(mpath.read_text(encoding="utf-8"))
        return MatchResultPublic.model_validate(data)

    def get_batch_detail(self, batch_id: str) -> BatchDetailPublic | None:
        bid = _validate_id(batch_id)
        bpath = self._batches_dir / f"{bid}.json"
        with self._lock:
            if not bpath.is_file():
                return None
            bdata = json.loads(bpath.read_text(encoding="utf-8"))
            matches: list[MatchResultPublic] = []
            for rid in bdata.get("match_record_ids") or []:
                m = self.get_match(str(rid))
                if m is not None:
                    matches.append(m)

        maps = sorted({m.match_meta.map_name for m in matches if m.match_meta.map_name})
        total_duels = sum(m.valid_aim_duels for m in matches)
        batch_averages = aggregate_batch_player_stats(matches)
        return BatchDetailPublic(
            batch_id=bid,
            name=str(bdata.get("name") or bid),
            mode=bdata.get("mode") or ("batch" if len(matches) > 1 else "single"),
            created_at_utc=str(bdata.get("created_at_utc") or ""),
            model_version=str(bdata.get("model_version") or "unknown"),
            match_count=len(matches),
            total_valid_duels=total_duels,
            maps=maps,
            batch_player_averages=batch_averages,
            matches=matches,
        )

    def list_batches(self) -> list[BatchSummaryPublic]:
        summaries: list[BatchSummaryPublic] = []
        with self._lock:
            batch_files = sorted(self._batches_dir.glob("*.json"))
            for bf in batch_files:
                try:
                    bdata = json.loads(bf.read_text(encoding="utf-8"))
                    rec_ids = list(bdata.get("match_record_ids") or [])
                    maps_set: set[str] = set()
                    total_duels = 0
                    valid_matches = 0
                    for rid in rec_ids:
                        mpath = self._matches_dir / f"{rid}.json"
                        if mpath.is_file():
                            mdata = json.loads(mpath.read_text(encoding="utf-8"))
                            valid_matches += 1
                            total_duels += int(mdata.get("valid_aim_duels") or 0)
                            mname = (mdata.get("match_meta") or {}).get("map_name")
                            if mname:
                                maps_set.add(str(mname))
                    summaries.append(
                        BatchSummaryPublic(
                            batch_id=str(bdata["batch_id"]),
                            name=str(bdata.get("name") or bdata["batch_id"]),
                            mode=bdata.get("mode") or "single",
                            created_at_utc=str(bdata.get("created_at_utc") or ""),
                            model_version=str(bdata.get("model_version") or "unknown"),
                            match_count=valid_matches,
                            total_valid_duels=total_duels,
                            maps=sorted(maps_set),
                        )
                    )
                except (OSError, ValueError, KeyError) as exc:
                    _ = exc
                    continue
        summaries.sort(key=lambda s: s.created_at_utc, reverse=True)
        return summaries

    def delete_batch(self, batch_id: str) -> bool:
        bid = _validate_id(batch_id)
        bpath = self._batches_dir / f"{bid}.json"
        with self._lock:
            if not bpath.is_file():
                return False
            bdata = json.loads(bpath.read_text(encoding="utf-8"))
            for rid in bdata.get("match_record_ids") or []:
                try:
                    clean_rid = _validate_id(str(rid))
                    mpath = self._matches_dir / f"{clean_rid}.json"
                    if mpath.is_file():
                        mpath.unlink()
                except ValueError:
                    continue
            bpath.unlink()
            return True

    def counts(self) -> tuple[int, int]:
        with self._lock:
            n_batches = sum(1 for _ in self._batches_dir.glob("*.json"))
            n_matches = sum(1 for _ in self._matches_dir.glob("*.json"))
        return n_batches, n_matches

    @staticmethod
    def _write_json_atomic(target: Path, payload: dict) -> None:
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)
