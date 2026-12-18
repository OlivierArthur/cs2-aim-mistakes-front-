"""Tests for single-match sanitization and multi-match batch player average aggregation."""

from __future__ import annotations

import pytest

from cs2_duel_front.batch_aggregator import (
    aggregate_batch_player_stats,
    sanitize_engine_match_output,
)


def _sample_raw_match(
    *,
    match_id: str,
    map_name: str,
    p1_duels: int,
    p1_won: int,
    p1_exp_wr: float,
    p1_rating: float,
    p1_pre_aim: float,
    p1_hs_pct: float,
    p1_shots: int,
) -> dict:
    p1_sum_score = round(p1_duels * p1_exp_wr, 4)
    p1_actual_wr = round(p1_won / p1_duels, 4)
    p1_dwae = round(p1_won - p1_sum_score, 4)
    return {
        "schema_version": "1.1.0",
        "model_version": "v5",
        "model_type": "ebm",
        "total_engagements": p1_duels + 4,
        "valid_aim_duels": p1_duels,
        "match_meta": {
            "match_id": match_id,
            "source": "faceit",
            "map_name": map_name,
            "rounds_parsed": 22,
            "players": [
                {"steamid64": "76561198000000001", "name": "Alpha", "team_start": 2},
                {"steamid64": "76561198000000002", "name": "Bravo", "team_start": 3},
            ],
            # Secret/internal field that must be stripped by sanitization
            "internal_server_path": "D:/secret/internal/path",
        },
        "player_ratings": [
            {
                "player_steamid": "76561198000000001",
                "player_name": "Alpha",
                "n_duels": p1_duels,
                "duels_won": p1_won,
                "duels_lost": p1_duels - p1_won,
                "aim_rating_100": p1_rating,
                "p_win_vs_benchmark": 0.56,
                "sum_performance_score": p1_sum_score,
                "expected_duel_win_rate": p1_exp_wr,
                "actual_duel_win_rate": p1_actual_wr,
                "overperformance": round(p1_actual_wr - p1_exp_wr, 4),
                "duel_wins_above_expected": p1_dwae,
                "mean_pre_los_p_win": 0.53,
                "mean_in_duel_p_win": 0.55,
                "mechanical_stats": {
                    "pre_aim_error_deg": p1_pre_aim,
                    "flick_lock_error_deg": 1.8,
                    "reaction_onset_ms": 340.0,
                    "counter_strafe_pct": 90.0,
                    "shot_hit_pct": 30.0,
                    "headshot_of_hits_pct": p1_hs_pct,
                    "recoil_error_deg": 1.9,
                    "n_duel_shots": p1_shots,
                },
                "duels_with_issues": 2,
                "total_issues": 2,
                "top_issues": [
                    {
                        "issue_type": "missed_counter_strafe",
                        "category": "movement",
                        "duels_affected": 2,
                        "occurrences": 2,
                        "mean_prob_drop_pp": 8.0,
                        "max_prob_drop_pp": 10.0,
                        "example_comment": "Fired above 34% accurate speed threshold.",
                    }
                ],
                "secret_raw_ebm_weights": [1.23, 4.56],
            }
        ],
        "duel_scores": [
            {
                "duel_id": f"{match_id}_d1",
                "round_num": 1,
                "player_steamid": "76561198000000001",
                "player_name": "Alpha",
                "opp_steamid": "76561198000000002",
                "performance_score": 0.55,
                "aim_rating_100": p1_rating,
                "duel_won": 1,
                "issues": [],
            }
        ],
    }


def test_batch_aggregation_computes_player_averages_and_keeps_per_match_history() -> None:
    m1 = sanitize_engine_match_output(
        _sample_raw_match(
            match_id="1-match-one",
            map_name="de_mirage",
            p1_duels=10,
            p1_won=7,
            p1_exp_wr=0.50,
            p1_rating=70.0,
            p1_pre_aim=4.0,
            p1_hs_pct=60.0,
            p1_shots=40,
        ),
        record_id="match_0001",
        batch_id="batch_abcd",
        original_filename="C:/Users/secret/Downloads/1-match-one.dem.zst",
        upload_source="web_batch",
    )
    m2 = sanitize_engine_match_output(
        _sample_raw_match(
            match_id="1-match-two",
            map_name="de_anubis",
            p1_duels=30,
            p1_won=15,
            p1_exp_wr=0.50,
            p1_rating=62.0,
            p1_pre_aim=6.0,
            p1_hs_pct=40.0,
            p1_shots=60,
        ),
        record_id="match_0002",
        batch_id="batch_abcd",
        original_filename="1-match-two.dem.zst",
        upload_source="web_batch",
    )

    # Local directory prefixes must be stripped from demo_filename
    assert m1.match_meta.demo_filename == "1-match-one.dem.zst"
    dumped_m1 = m1.model_dump_json()
    assert "secret_raw_ebm_weights" not in dumped_m1
    assert "internal_server_path" not in dumped_m1

    agg = aggregate_batch_player_stats([m1, m2])
    assert len(agg) == 1
    p = agg[0]
    assert p.player_name == "Alpha"
    assert p.matches_played == 2
    assert p.total_duels == 40
    assert p.duels_won == 22
    assert p.duels_lost == 18
    assert p.actual_duel_win_rate == pytest.approx(22 / 40)
    assert p.expected_duel_win_rate == pytest.approx(0.50)
    assert p.total_duel_wins_above_expected == pytest.approx(2.0)
    assert p.avg_dwae_per_match == pytest.approx(1.0)
    assert p.avg_aim_rating_100 == pytest.approx(66.0)
    # Duel-weighted rating: (70*10 + 62*30) / 40 = 64.0
    assert p.duel_weighted_aim_rating_100 == pytest.approx(64.0)
    # Duel-weighted pre-aim: (4.0*10 + 6.0*30) / 40 = 5.5
    assert p.mechanical_stats.pre_aim_error_deg == pytest.approx(5.5)
    # Shot-weighted HS%: (60*40 + 40*60) / 100 = 48.0
    assert p.mechanical_stats.headshot_of_hits_pct == pytest.approx(48.0)
    assert len(p.match_history) == 2
    assert {h.map_name for h in p.match_history} == {"de_mirage", "de_anubis"}
