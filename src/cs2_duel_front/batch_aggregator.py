"""Sanitization of per-match engine outputs and multi-match batch player aggregation."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from cs2_duel_front.schemas import (
    DuelIssuePublic,
    DuelScorePublic,
    MatchMetaPublic,
    MatchResultPublic,
    MechanicalStatsPublic,
    PlayerBatchMatchPoint,
    PlayerBatchStatsPublic,
    PlayerMatchStatsPublic,
    TopIssuePublic,
)

_DUEL_WEIGHTED_MECH_FIELDS = (
    "pre_aim_error_deg",
    "flick_lock_error_deg",
    "flick_closing_speed_deg_s",
    "reaction_onset_ms",
    "flick_overshoot_deg",
    "angle_distance_u",
    "angle_distance_advantage_u",
)

_SHOT_WEIGHTED_MECH_FIELDS = (
    "counter_strafe_pct",
    "shot_hit_pct",
    "headshot_of_hits_pct",
    "horizontal_aim_error_deg",
    "recoil_error_deg",
)


def sanitize_engine_match_output(
    raw_result: dict[str, Any],
    *,
    record_id: str,
    batch_id: str,
    original_filename: str,
    upload_source: Literal["web_single", "web_batch", "chrome_extension"] = "web_single",
    faceit_match_url: str | None = None,
    created_at_utc: str | None = None,
) -> MatchResultPublic:
    """Convert raw `bundle.rate_demo(...)` output into a strictly whitelisted `MatchResultPublic`."""
    raw_meta = dict(raw_result.get("match_meta") or {})
    players_meta = raw_meta.get("players") or []
    meta_by_sid: dict[str, dict[str, Any]] = {}
    name_by_sid: dict[str, str] = {}
    for p in players_meta:
        if isinstance(p, dict) and p.get("steamid64"):
            sid = str(p["steamid64"])
            meta_by_sid[sid] = p
            if p.get("name"):
                name_by_sid[sid] = str(p["name"])

    for pr in raw_result.get("player_ratings") or []:
        sid = str(pr.get("player_steamid") or "")
        pname = str(pr.get("player_name") or "")
        if sid and pname and sid not in name_by_sid:
            name_by_sid[sid] = pname

    safe_demo_name = Path(original_filename).name if original_filename else None
    if not safe_demo_name and raw_meta.get("demo_filename"):
        safe_demo_name = Path(str(raw_meta["demo_filename"])).name

    match_meta = MatchMetaPublic(
        match_id=str(raw_meta.get("match_id") or record_id),
        source=str(raw_meta.get("source") or "unknown"),
        map_name=str(raw_meta.get("map_name") or "unknown"),
        tickrate=int(raw_meta.get("tickrate") or 64),
        demo_filename=safe_demo_name,
        rounds_parsed=int(raw_meta.get("rounds_parsed") or 0),
        knife_round_excluded=bool(raw_meta.get("knife_round_excluded", False)),
    )

    player_ratings: list[PlayerMatchStatsPublic] = []
    for pr in raw_result.get("player_ratings") or []:
        sid = str(pr.get("player_steamid") or "")
        pmeta = meta_by_sid.get(sid, {})
        mech = MechanicalStatsPublic.model_validate(pr.get("mechanical_stats") or {})
        top_issues = [
            TopIssuePublic.model_validate(iss) for iss in (pr.get("top_issues") or [])
        ]
        player_ratings.append(
            PlayerMatchStatsPublic(
                player_steamid=sid,
                player_name=str(pr.get("player_name") or name_by_sid.get(sid, sid)),
                team_start=pmeta.get("team_start"),
                faceit_elo=pmeta.get("faceit_elo"),
                skill_level=pmeta.get("skill_level"),
                n_duels=int(pr.get("n_duels") or 0),
                duels_won=int(pr.get("duels_won") or 0),
                duels_lost=int(pr.get("duels_lost") or 0),
                aim_rating_100=(
                    float(pr["aim_rating_100"]) if pr.get("aim_rating_100") is not None else None
                ),
                p_win_vs_benchmark=(
                    float(pr["p_win_vs_benchmark"])
                    if pr.get("p_win_vs_benchmark") is not None
                    else None
                ),
                expected_duel_win_rate=float(pr.get("expected_duel_win_rate") or 0.0),
                actual_duel_win_rate=float(pr.get("actual_duel_win_rate") or 0.0),
                overperformance=float(pr.get("overperformance") or 0.0),
                duel_wins_above_expected=float(pr.get("duel_wins_above_expected") or 0.0),
                sum_performance_score=float(pr.get("sum_performance_score") or 0.0),
                mean_pre_los_p_win=(
                    float(pr["mean_pre_los_p_win"])
                    if pr.get("mean_pre_los_p_win") is not None
                    else None
                ),
                mean_in_duel_p_win=(
                    float(pr["mean_in_duel_p_win"])
                    if pr.get("mean_in_duel_p_win") is not None
                    else None
                ),
                mean_ticks_per_duel=float(pr.get("mean_ticks_per_duel") or 0.0),
                mechanical_stats=mech,
                duels_with_issues=int(pr.get("duels_with_issues") or 0),
                total_issues=int(pr.get("total_issues") or 0),
                top_issues=top_issues,
            )
        )

    duel_scores: list[DuelScorePublic] = []
    for ds in raw_result.get("duel_scores") or []:
        sid = str(ds.get("player_steamid") or "")
        opp_sid = str(ds.get("opp_steamid") or "")
        issues = [DuelIssuePublic.model_validate(iss) for iss in (ds.get("issues") or [])]
        duel_scores.append(
            DuelScorePublic(
                duel_id=str(ds.get("duel_id") or ""),
                round_num=int(ds.get("round_num") or 0),
                player_steamid=sid,
                player_name=str(ds.get("player_name") or name_by_sid.get(sid, sid)),
                opp_steamid=opp_sid,
                opp_name=name_by_sid.get(opp_sid, opp_sid),
                performance_score=float(ds.get("performance_score") or 0.0),
                aim_rating_100=(
                    float(ds["aim_rating_100"]) if ds.get("aim_rating_100") is not None else None
                ),
                p_win_vs_benchmark=(
                    float(ds["p_win_vs_benchmark"])
                    if ds.get("p_win_vs_benchmark") is not None
                    else None
                ),
                pre_los_mean_p_win=(
                    float(ds["pre_los_mean_p_win"])
                    if ds.get("pre_los_mean_p_win") is not None
                    else None
                ),
                in_duel_mean_p_win=(
                    float(ds["in_duel_mean_p_win"])
                    if ds.get("in_duel_mean_p_win") is not None
                    else None
                ),
                n_ticks=int(ds.get("n_ticks") or 0),
                duel_won=int(ds.get("duel_won") or 0),
                issues=issues,
            )
        )

    ts = created_at_utc or datetime.now(UTC).isoformat()
    return MatchResultPublic(
        record_id=record_id,
        batch_id=batch_id,
        created_at_utc=ts,
        schema_version=str(raw_result.get("schema_version") or "1.1.0"),
        model_version=str(raw_result.get("model_version") or "unknown"),
        model_type=str(raw_result.get("model_type") or "ebm"),
        upload_source=upload_source,
        faceit_match_url=faceit_match_url,
        match_meta=match_meta,
        total_engagements=int(raw_result.get("total_engagements") or 0),
        valid_aim_duels=int(raw_result.get("valid_aim_duels") or 0),
        player_ratings=player_ratings,
        duel_scores=duel_scores,
    )


def _weighted_avg(pairs: list[tuple[float, float]], ndigits: int = 2) -> float | None:
    if not pairs:
        return None
    total_w = sum(w for _, w in pairs)
    if total_w <= 0:
        return round(sum(v for v, _ in pairs) / len(pairs), ndigits)
    return round(sum(v * w for v, w in pairs) / total_w, ndigits)


def aggregate_batch_player_stats(matches: list[MatchResultPublic]) -> list[PlayerBatchStatsPublic]:
    """Compute per-player average and aggregate statistics across all matches in a batch."""
    if not matches:
        return []

    by_player: dict[str, list[tuple[MatchResultPublic, PlayerMatchStatsPublic]]] = defaultdict(list)
    for match in matches:
        for pr in match.player_ratings:
            by_player[pr.player_steamid].append((match, pr))

    aggregated: list[PlayerBatchStatsPublic] = []
    for sid, entries in by_player.items():
        matches_played = len(entries)
        latest_name = sid
        for _, pr in reversed(entries):
            if pr.player_name and pr.player_name != sid:
                latest_name = pr.player_name
                break

        total_duels = sum(pr.n_duels for _, pr in entries)
        duels_won = sum(pr.duels_won for _, pr in entries)
        duels_lost = sum(pr.duels_lost for _, pr in entries)
        avg_duels = round(total_duels / matches_played, 1) if matches_played > 0 else 0.0

        sum_perf = sum(
            pr.sum_performance_score
            if pr.sum_performance_score > 0
            else (pr.expected_duel_win_rate * pr.n_duels)
            for _, pr in entries
        )
        expected_wr = round(sum_perf / total_duels, 4) if total_duels > 0 else 0.0
        actual_wr = round(duels_won / total_duels, 4) if total_duels > 0 else 0.0
        overperf = round(actual_wr - expected_wr, 4)

        total_dwae = round(sum(pr.duel_wins_above_expected for _, pr in entries), 4)
        avg_dwae = round(total_dwae / matches_played, 4) if matches_played > 0 else 0.0

        rating_vals = [pr.aim_rating_100 for _, pr in entries if pr.aim_rating_100 is not None]
        rating_weighted_pairs = [
            (pr.aim_rating_100, float(max(pr.n_duels, 1)))
            for _, pr in entries
            if pr.aim_rating_100 is not None
        ]
        avg_rating = round(sum(rating_vals) / len(rating_vals), 1) if rating_vals else None
        weighted_rating = _weighted_avg(rating_weighted_pairs, ndigits=1)

        bench_pairs = [
            (pr.p_win_vs_benchmark, float(max(pr.n_duels, 1)))
            for _, pr in entries
            if pr.p_win_vs_benchmark is not None
        ]
        pre_los_pairs = [
            (pr.mean_pre_los_p_win, float(max(pr.n_duels, 1)))
            for _, pr in entries
            if pr.mean_pre_los_p_win is not None
        ]
        in_duel_pairs = [
            (pr.mean_in_duel_p_win, float(max(pr.n_duels, 1)))
            for _, pr in entries
            if pr.mean_in_duel_p_win is not None
        ]

        mech_kwargs: dict[str, Any] = {}
        for field_name in _DUEL_WEIGHTED_MECH_FIELDS:
            fpairs = [
                (float(getattr(pr.mechanical_stats, field_name)), float(max(pr.n_duels, 1)))
                for _, pr in entries
                if getattr(pr.mechanical_stats, field_name) is not None
            ]
            nd = 1 if field_name.endswith(("_ms", "_u", "_deg_s")) else 2
            mech_kwargs[field_name] = _weighted_avg(fpairs, ndigits=nd)

        total_shots = sum(int(pr.mechanical_stats.n_duel_shots or 0) for _, pr in entries)
        mech_kwargs["n_duel_shots"] = total_shots
        for field_name in _SHOT_WEIGHTED_MECH_FIELDS:
            fpairs = [
                (
                    float(getattr(pr.mechanical_stats, field_name)),
                    float(max(pr.mechanical_stats.n_duel_shots, pr.n_duels, 1)),
                )
                for _, pr in entries
                if getattr(pr.mechanical_stats, field_name) is not None
            ]
            nd = 1 if field_name.endswith("_pct") else 2
            mech_kwargs[field_name] = _weighted_avg(fpairs, ndigits=nd)

        duels_with_issues = sum(pr.duels_with_issues for _, pr in entries)
        total_issues = sum(pr.total_issues for _, pr in entries)

        # Roll up top coaching issues across all matches in the batch
        issue_rollup: dict[str, dict[str, Any]] = {}
        for _, pr in entries:
            for iss in pr.top_issues:
                bucket = issue_rollup.setdefault(
                    iss.issue_type,
                    {
                        "issue_type": iss.issue_type,
                        "category": iss.category,
                        "duels_affected": 0,
                        "occurrences": 0,
                        "weighted_drop_sum": 0.0,
                        "max_prob_drop_pp": 0.0,
                        "example_comment": iss.example_comment,
                    },
                )
                w = max(iss.duels_affected, 1)
                bucket["duels_affected"] += iss.duels_affected
                bucket["occurrences"] += max(iss.occurrences, iss.duels_affected)
                bucket["weighted_drop_sum"] += iss.mean_prob_drop_pp * w
                if iss.max_prob_drop_pp >= bucket["max_prob_drop_pp"]:
                    bucket["max_prob_drop_pp"] = iss.max_prob_drop_pp
                    if iss.example_comment:
                        bucket["example_comment"] = iss.example_comment

        rolled_issues: list[TopIssuePublic] = []
        for b in issue_rollup.values():
            denom = max(b["duels_affected"], 1)
            rolled_issues.append(
                TopIssuePublic(
                    issue_type=b["issue_type"],
                    category=b["category"],
                    duels_affected=b["duels_affected"],
                    occurrences=b["occurrences"],
                    mean_prob_drop_pp=round(b["weighted_drop_sum"] / denom, 1),
                    max_prob_drop_pp=round(b["max_prob_drop_pp"], 1),
                    example_comment=b["example_comment"],
                )
            )
        rolled_issues.sort(
            key=lambda i: (i.duels_affected * i.mean_prob_drop_pp, i.duels_affected),
            reverse=True,
        )

        history = [
            PlayerBatchMatchPoint(
                record_id=m.record_id,
                match_id=m.match_meta.match_id,
                map_name=m.match_meta.map_name,
                demo_filename=m.match_meta.demo_filename,
                n_duels=pr.n_duels,
                duels_won=pr.duels_won,
                aim_rating_100=pr.aim_rating_100,
                actual_duel_win_rate=pr.actual_duel_win_rate,
                expected_duel_win_rate=pr.expected_duel_win_rate,
                duel_wins_above_expected=pr.duel_wins_above_expected,
            )
            for m, pr in entries
        ]

        aggregated.append(
            PlayerBatchStatsPublic(
                player_steamid=sid,
                player_name=latest_name,
                matches_played=matches_played,
                total_duels=total_duels,
                avg_duels_per_match=avg_duels,
                duels_won=duels_won,
                duels_lost=duels_lost,
                avg_aim_rating_100=avg_rating,
                duel_weighted_aim_rating_100=weighted_rating,
                avg_p_win_vs_benchmark=_weighted_avg(bench_pairs, ndigits=4),
                actual_duel_win_rate=actual_wr,
                expected_duel_win_rate=expected_wr,
                overperformance=overperf,
                total_duel_wins_above_expected=total_dwae,
                avg_dwae_per_match=avg_dwae,
                mean_pre_los_p_win=_weighted_avg(pre_los_pairs, ndigits=4),
                mean_in_duel_p_win=_weighted_avg(in_duel_pairs, ndigits=4),
                mechanical_stats=MechanicalStatsPublic(**mech_kwargs),
                duels_with_issues=duels_with_issues,
                total_issues=total_issues,
                top_issues=rolled_issues[:4],
                match_history=history,
            )
        )

    aggregated.sort(
        key=lambda p: (
            p.duel_weighted_aim_rating_100
            if p.duel_weighted_aim_rating_100 is not None
            else -1.0,
            p.total_duel_wins_above_expected,
            p.total_duels,
        ),
        reverse=True,
    )
    return aggregated
