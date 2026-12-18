"""Whitelisted public API schemas guaranteeing zero leakage of model weights or paths."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class MechanicalStatsPublic(BaseModel):
    """Real physical CS2 mechanical telemetry stats per player (degrees, %, ms, Hammer u)."""

    model_config = ConfigDict(extra="ignore")

    pre_aim_error_deg: float | None = None
    flick_lock_error_deg: float | None = None
    flick_closing_speed_deg_s: float | None = None
    reaction_onset_ms: float | None = None
    flick_overshoot_deg: float | None = None
    angle_distance_u: float | None = None
    angle_distance_advantage_u: float | None = None
    counter_strafe_pct: float | None = None
    shot_hit_pct: float | None = None
    headshot_of_hits_pct: float | None = None
    horizontal_aim_error_deg: float | None = None
    recoil_error_deg: float | None = None
    n_duel_shots: int = 0


class TopIssuePublic(BaseModel):
    """Aggregated player coaching issue summary."""

    model_config = ConfigDict(extra="ignore")

    issue_type: str
    category: str = ""
    duels_affected: int = 0
    occurrences: int = 0
    mean_prob_drop_pp: float = 0.0
    max_prob_drop_pp: float = 0.0
    example_comment: str = ""


class DuelIssuePublic(BaseModel):
    """Single deduplicated coaching issue within one duel."""

    model_config = ConfigDict(extra="ignore")

    issue_type: str
    category: str = ""
    target_metric: str = ""
    prob_drop_pp: float = 0.0
    tick: int | None = None
    shot_index: int | None = None
    comment: str = ""


class DuelScorePublic(BaseModel):
    """Per-duel win probability & rating summary for one player perspective."""

    model_config = ConfigDict(extra="ignore")

    duel_id: str
    round_num: int
    player_steamid: str
    player_name: str = ""
    opp_steamid: str
    opp_name: str = ""
    performance_score: float
    aim_rating_100: float | None = None
    p_win_vs_benchmark: float | None = None
    pre_los_mean_p_win: float | None = None
    in_duel_mean_p_win: float | None = None
    n_ticks: int = 0
    duel_won: int
    issues: list[DuelIssuePublic] = Field(default_factory=list)


class PlayerMatchStatsPublic(BaseModel):
    """Per-player statistics for a single CS2 match."""

    model_config = ConfigDict(extra="ignore")

    player_steamid: str
    player_name: str = ""
    team_start: int | None = None
    faceit_elo: int | None = None
    skill_level: int | None = None
    n_duels: int
    duels_won: int
    duels_lost: int
    aim_rating_100: float | None = None
    p_win_vs_benchmark: float | None = None
    expected_duel_win_rate: float
    actual_duel_win_rate: float
    overperformance: float
    duel_wins_above_expected: float
    sum_performance_score: float = 0.0
    mean_pre_los_p_win: float | None = None
    mean_in_duel_p_win: float | None = None
    mean_ticks_per_duel: float = 0.0
    mechanical_stats: MechanicalStatsPublic = Field(default_factory=MechanicalStatsPublic)
    duels_with_issues: int = 0
    total_issues: int = 0
    top_issues: list[TopIssuePublic] = Field(default_factory=list)


class MatchMetaPublic(BaseModel):
    """Sanitized match metadata (strips any local filesystem paths)."""

    model_config = ConfigDict(extra="ignore")

    match_id: str
    source: str = "unknown"
    map_name: str = "unknown"
    tickrate: int = 64
    demo_filename: str | None = None
    rounds_parsed: int = 0
    knife_round_excluded: bool = False


class MatchResultPublic(BaseModel):
    """Complete public per-match dashboard payload."""

    model_config = ConfigDict(extra="forbid")

    record_id: str
    batch_id: str
    created_at_utc: str
    schema_version: str = "1.1.0"
    model_version: str
    model_type: str = "ebm"
    upload_source: Literal["web_single", "web_batch", "chrome_extension"] = "web_single"
    faceit_match_url: str | None = None
    match_meta: MatchMetaPublic
    total_engagements: int = 0
    valid_aim_duels: int = 0
    player_ratings: list[PlayerMatchStatsPublic] = Field(default_factory=list)
    duel_scores: list[DuelScorePublic] = Field(default_factory=list)


class PlayerBatchMatchPoint(BaseModel):
    """Compact per-match data point for a player inside a batch."""

    model_config = ConfigDict(extra="forbid")

    record_id: str
    match_id: str
    map_name: str
    demo_filename: str | None = None
    n_duels: int
    duels_won: int
    aim_rating_100: float | None = None
    actual_duel_win_rate: float
    expected_duel_win_rate: float
    duel_wins_above_expected: float


class PlayerBatchStatsPublic(BaseModel):
    """Aggregated player average statistics across all matches they played in a batch."""

    model_config = ConfigDict(extra="forbid")

    player_steamid: str
    player_name: str = ""
    matches_played: int
    total_duels: int
    avg_duels_per_match: float
    duels_won: int
    duels_lost: int
    avg_aim_rating_100: float | None = None
    duel_weighted_aim_rating_100: float | None = None
    avg_p_win_vs_benchmark: float | None = None
    actual_duel_win_rate: float
    expected_duel_win_rate: float
    overperformance: float
    total_duel_wins_above_expected: float
    avg_dwae_per_match: float
    mean_pre_los_p_win: float | None = None
    mean_in_duel_p_win: float | None = None
    mechanical_stats: MechanicalStatsPublic = Field(default_factory=MechanicalStatsPublic)
    duels_with_issues: int = 0
    total_issues: int = 0
    top_issues: list[TopIssuePublic] = Field(default_factory=list)
    match_history: list[PlayerBatchMatchPoint] = Field(default_factory=list)


class BatchSummaryPublic(BaseModel):
    """Lightweight batch card metadata for sidebar / history selector."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    name: str
    mode: Literal["single", "batch", "chrome_extension"]
    created_at_utc: str
    model_version: str
    match_count: int
    total_valid_duels: int
    maps: list[str] = Field(default_factory=list)


class BatchDetailPublic(BaseModel):
    """Full batch payload containing both batch player averages and per-match stats."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    name: str
    mode: Literal["single", "batch", "chrome_extension"]
    created_at_utc: str
    model_version: str
    match_count: int
    total_valid_duels: int
    maps: list[str] = Field(default_factory=list)
    batch_player_averages: list[PlayerBatchStatsPublic] = Field(default_factory=list)
    matches: list[MatchResultPublic] = Field(default_factory=list)


class JobItemStatus(BaseModel):
    """Per-file progress entry inside an upload/ingestion job."""

    model_config = ConfigDict(extra="forbid")

    filename: str
    display_label: str | None = None
    status: Literal["queued", "downloading", "analyzing", "done", "error"]
    stage_label: str = "Queued"
    progress_pct: int = 0
    record_id: str | None = None
    match_id: str | None = None
    map_name: str | None = None
    valid_duels: int | None = None
    error: str | None = None


class JobStatusPublic(BaseModel):
    """Live background processing job status."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    batch_id: str
    batch_name: str
    mode: Literal["single", "batch", "chrome_extension"]
    status: Literal["queued", "running", "completed", "partial_error", "failed"]
    created_at_utc: str
    started_at_utc: str | None = None
    finished_at_utc: str | None = None
    elapsed_seconds: float = 0.0
    current_stage: str = "Queued"
    progress_pct: int = 0
    completed_count: int = 0
    total_count: int = 0
    state_version: int = 0
    awaiting_more: bool = False
    target_count: int | None = None
    model_version: str | None = None
    items: list[JobItemStatus] = Field(default_factory=list)
    error: str | None = None


class ServerStatusPublic(BaseModel):
    """Public server status — exposes ONLY version tags, never weights or paths."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    active_model_version: str | None = None
    available_versions: list[str] = Field(default_factory=list)
    model_loaded: bool = False
    active_jobs: int = 0
    stored_batches: int = 0
    stored_matches: int = 0
    armed_batch_size: int = 8
    message: str | None = None


class FaceitExtensionIngestRequest(BaseModel):
    """Payload sent by the Chrome extension when submitting a FACEIT match by signed demo URL."""

    model_config = ConfigDict(extra="forbid")

    faceit_match_id: str
    demo_download_url: str
    faceit_match_url: str | None = None
    map_name: str | None = None
    team_a_name: str | None = None
    team_b_name: str | None = None
    existing_batch_id: str | None = None


class ArmedBatchStartRequest(BaseModel):
    """Payload to start an Armed Batch Download capture session."""

    model_config = ConfigDict(extra="forbid")

    batch_name: str | None = None
    target_size: int | None = None


class ArmedBatchEnqueueRequest(BaseModel):
    """Payload to enqueue a captured FACEIT replay URL into an active Armed Batch session."""

    model_config = ConfigDict(extra="forbid")

    faceit_match_id: str
    demo_download_url: str
    faceit_match_url: str | None = None
    map_name: str | None = None
    team_a_name: str | None = None
    team_b_name: str | None = None
