"""Unit tests for the ball-by-ball game-style profiler (no database)."""
from app.analytics import game_style as gs

P, Q, R, B1, B2 = "p", "q", "r", "bowl1", "bowl2"


def ball(over, seq, batter, non_striker, bowler, runs=0, *, four=False, six=False, faced=True, legal=True,
         phase="powerplay", out=None, extras=None, total=None):
    wickets = []
    if out:
        wickets.append({"player_out": out[0], "type": out[1], "batter_dismissed": True,
                        "bowler_wicket": out[1] not in ("run out", "retired hurt")})
    return {"over": over, "seq": seq, "batter": batter, "non_striker": non_striker, "bowler": bowler,
            "batter_runs": runs, "total_runs": runs if total is None else total, "bowling_runs": runs if total is None else total,
            "faced": faced, "legal": legal, "four": four, "six": six, "phase": phase, "extras": extras or set(), "wickets": wickets}


def innings(deliveries, number=1, iid="i1", won=None):
    return {"innings_id": iid, "match_id": "m1", "innings_number": number, "match_format": "T20", "won": won, "deliveries": deliveries}


def test_bowler_family_mapping():
    assert gs.bowler_family("Right-arm Off Break", "Spin") == "Off-spin"
    assert gs.bowler_family("Right-arm Leg Break", "Spin") == "Wrist spin"
    assert gs.bowler_family("Left-arm Orthodox", "Spin") == "Left-arm finger spin"
    assert gs.bowler_family("Left-arm Fast-Medium", "Pace") == "Left-arm pace"
    assert gs.bowler_family("Right-arm Fast", "Pace") == "Right-arm pace"
    assert gs.bowler_family(None, "Pace") == "Pace (arm unknown)"
    assert gs.bowler_family(None, None) is None


def test_arrival_context_and_position():
    inns = innings([
        ball(0, 1, Q, R, B1, 4, four=True),
        ball(0, 2, Q, R, B1, 0, out=(Q, "bowled")),
        ball(0, 3, P, R, B1, 1),
        ball(0, 4, R, P, B1, 0),
    ])
    v = gs.batting_innings_view(inns, P)
    assert v["arrival"] == {"runs": 4, "wickets": 1, "legal_balls": 2, "position": 3}
    assert v["runs"] == 1 and v["balls"] == 1 and not v["dismissed"]


def test_dot_streak_pressure_and_dismissal_buckets():
    seq = [ball(0, i + 1, P, Q, B1, 0) for i in range(3)] + [ball(0, 4, P, Q, B1, 0, out=(P, "caught"))]
    prof = gs.batting_profile([innings(seq)], P, "T20", {B1: ("Right-arm Off Break", "Spin")})
    streaks = {r["streak"]: r for r in prof["pressure"]["by_dot_streak"]}
    assert streaks["0"]["balls"] == 1 and streaks["1"]["balls"] == 1 and streaks["2"]["balls"] == 1
    assert streaks["3+"]["balls"] == 1 and streaks["3+"]["dismissals"] == 1
    assert prof["pressure"]["dismissals_after_two_dots"] == 1
    # 4th ball dismissal falls in the 1-5 tempo bucket
    assert prof["tempo"]["buckets"][0]["dismissals"] == 1
    assert prof["bowler_families"]["rows"][0]["family"] == "Off-spin"
    assert prof["bowler_families"]["rows"][0]["dismissals"] == 1


def test_run_out_as_non_striker_counts_as_dismissal():
    inns = innings([
        ball(0, 1, P, Q, B1, 1),
        ball(0, 2, Q, P, B1, 0, out=(P, "run out")),
    ])
    prof = gs.batting_profile([inns], P, "T20", {})
    assert prof["totals"]["dismissals"] == 1
    assert prof["totals"]["balls"] == 1


def test_scoring_mix_and_conversion():
    seq = [ball(0, i + 1, P, Q, B1, 4, four=True) for i in range(7)] + [ball(1, 1, P, Q, B1, 1)]
    prof = gs.batting_profile([innings(seq)], P, "T20", {})
    shots = {s["shot"]: s for s in prof["scoring_mix"]["shots"]}
    assert shots["Fours"]["runs"] == 28 and shots["Singles"]["runs"] == 1
    assert prof["scoring_mix"]["boundary_run_share"] == round(28 * 100 / 29, 2)
    conv = prof["conversions"][0]
    assert conv["from"] == 25 and conv["innings_reaching"] == 1 and conv["converted"] == 0


def test_bowling_workload_spells_and_victims():
    d = []
    # Bowler bowls overs 0, 2 (one spell) and 10 (new spell); bowls the opener with the 3rd ball of over 2, after two dots.
    for ov in (0, 2, 10):
        for s in range(1, 7):
            out = (Q, "bowled") if (ov == 2 and s == 3) else None
            batter = Q if ov < 2 or (ov == 2 and s <= 3) else R
            d.append(ball(ov, s, batter, P, B1, 1 if s == 6 else 0, out=out, phase="powerplay" if ov < 6 else "middle"))
        d.append(ball(ov + 1, 1, P, batter, B2, 0))
    d.insert(1, ball(0, 2, Q, P, B1, 1, faced=False, legal=False, extras={"wides"}))
    prof = gs.bowling_profile([innings(d)], B1, "T20")
    assert prof["spells"]["count"] == 2
    assert [r["position"] for r in prof["spells"]["by_position"]] == ["1st over", "2nd over", "3rd over"]
    assert prof["totals"]["wickets"] == 1
    top = next(v for v in prof["wicket_profile"]["victims"] if v["group"].startswith("Top"))
    assert top["count"] == 1
    assert prof["wicket_profile"]["stumps_share"] == 100.0
    assert prof["discipline"]["wides"] == 1
    assert prof["pressure"]["wickets_after_two_dots"] == 1


def test_trait_percentiles_respect_direction_and_min_population():
    peers = [{"dot_percentage": float(v), "strike_rate": float(v)} for v in range(20, 40)]
    spec = [("strike_rate", "Tempo", "", False, False), ("dot_percentage", "Dots", "", True, False),
            ("death_strike_rate", "Finishing", "", False, True)]
    out = gs.trait_percentiles({"strike_rate": 39.0, "dot_percentage": 20.0}, peers, spec, limited=False)
    assert [t["key"] for t in out] == ["strike_rate", "dot_percentage"]
    assert out[0]["percentile"] > 90 and out[1]["percentile"] > 90
    few = gs.trait_percentiles({"strike_rate": 1.0}, peers[:5], spec[:1], limited=True)
    assert few[0]["percentile"] is None


def test_archetype_requires_phase_usage():
    traits = [{"key": k, "percentile": 90} for k in ("strike_rate", "boundary_percentage", "sixes_per_100", "death_strike_rate", "powerplay_strike_rate", "balls_per_dismissal")]
    opener = {"phases": [{"phase": "powerplay", "ball_share": 55}, {"phase": "middle", "ball_share": 40}, {"phase": "death", "ball_share": 5}], "tempo": {}}
    tags = [t["tag"] for t in gs.batting_archetype(traits, opener, "short")["tags"]]
    assert "Powerplay enforcer" in tags and "Finisher" not in tags
