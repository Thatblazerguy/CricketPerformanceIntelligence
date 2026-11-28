"""Player game-style profile: how a player bats and bowls, benchmarked against peers.

The heavy lifting is in :mod:`app.analytics.game_style`; this module only loads
ball-by-ball sequences for the player's innings and the peer-group aggregates.
"""
from __future__ import annotations

from collections import defaultdict
from threading import Lock
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.analytics import game_style as gs
from app.api.routes.insights import _cached, _match_filters, _rows
from app.db.session import get_db

router = APIRouter()

_PEERS: Dict[tuple, dict] = {}
_PEERS_LOCK = Lock()


def _peer_cached(key: tuple, build) -> dict:
    """Peer baselines are shared by every player in a format, so they get their own (small, rarely evicted) cache."""
    with _PEERS_LOCK:
        if key in _PEERS:
            return _PEERS[key]
    value = build()
    with _PEERS_LOCK:
        if len(_PEERS) >= 48:
            _PEERS.pop(next(iter(_PEERS)))
        _PEERS[key] = value
    return value


def clear_cache() -> None:
    with _PEERS_LOCK:
        _PEERS.clear()


PEER_MIN_BALLS = {"short": 250, "one_day": 400, "long": 900}
FORMATS = {"T20", "T20I", "ODI", "ODM", "Test", "MDM"}


@router.get("/players/{player_id}/game-style")
def player_game_style(
    player_id: str,
    format: Optional[str] = None,
    gender: Optional[str] = None,
    competition: Optional[str] = None,
    start_year: Optional[int] = None,
    end_year: Optional[int] = None,
    season: Optional[str] = None,
    venue_id: Optional[str] = None,
    vs_team_id: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Batting and bowling style profile, peer percentiles, archetype tags, evidence-linked insights and a tactical plan.

    Peers are every player in the same format, gender, competition, season and year range with a
    minimum sample; venue and opponent filters narrow only the player's own sample."""
    if format and format not in FORMATS:
        raise HTTPException(status_code=422, detail=f"Unknown format {format}.")
    if not db.execute(text("SELECT 1 FROM players WHERE id = :pid"), {"pid": player_id}).scalar():
        raise HTTPException(status_code=404, detail="Player not found")
    gender = (gender or _dominant_gender(db, player_id)).lower()
    key = ("game-style", player_id, format, gender, competition, start_year, end_year, season, venue_id, vs_team_id)
    return _cached(key, lambda: _build(db, player_id, format, gender, competition, start_year, end_year, season, venue_id, vs_team_id))


def _dominant_gender(db: Session, player_id: str) -> str:
    row = db.execute(text("""
        SELECT lower(m.gender) FROM match_innings mi JOIN matches m ON m.id = mi.match_id
        WHERE mi.id = ANY(ARRAY(SELECT innings_id FROM deliveries WHERE batter_id = :pid OR bowler_id = :pid LIMIT 400))
        GROUP BY 1 ORDER BY count(*) DESC LIMIT 1"""), {"pid": player_id}).first()
    return row[0] if row and row[0] in ("male", "female") else "male"


def _build(db, player_id, fmt, gender, competition, start_year, end_year, season, venue_id, vs_team_id):
    params: dict = {"pid": player_id}
    mf = _match_filters(params, format=fmt, gender=gender, competition=competition, start_year=start_year,
                        end_year=end_year, season=season, venue_id=venue_id)
    opp_bat = opp_bowl = ""
    if vs_team_id:
        params["vs_team_id"] = vs_team_id
        opp_bat = "AND (CASE WHEN mi.batting_team_id = m.team1_id THEN m.team2_id ELSE m.team1_id END) = :vs_team_id"
        opp_bowl = "AND mi.batting_team_id = :vs_team_id"

    bat_inns = _load_innings(db, params, mf, opp_bat, "d.batter_id = :pid OR d.non_striker_id = :pid", bowler_extras=False)
    bowl_inns = _load_innings(db, params, mf, opp_bowl, "d.bowler_id = :pid", bowler_extras=True)

    styles: Dict[str, list] = defaultdict(lambda: [None, None])
    for r in db.execute(text("""SELECT player_id, attribute_type, MIN(attribute_value) FROM player_attributes
                                WHERE attribute_type IN ('bowling_style', 'bowling_type') GROUP BY 1, 2""")):
        styles[r[0]][0 if r[1] == "bowling_style" else 1] = r[2]
    bowler_styles = {k: tuple(v) for k, v in styles.items()}

    fam = gs.format_family(fmt)
    limited = fam != "long"
    bat = gs.batting_profile(bat_inns, player_id, fmt, bowler_styles) if bat_inns else None
    bowl = gs.bowling_profile(bowl_inns, player_id, fmt) if bowl_inns else None
    if bat and not bat["totals"]["balls"]:
        bat = None
    if bowl and not bowl["totals"]["legal_balls"]:
        bowl = None

    # Peers share the competitive context (format, gender, competition, season, years) but not venue/opponent.
    peer_params: dict = {}
    peer_mf = _match_filters(peer_params, format=fmt, gender=gender, competition=competition,
                             start_year=start_year, end_year=end_year, season=season)
    peer_note = None
    bat_traits = bowl_traits = []
    if fmt:
        settle = gs.SETTLE_BALLS[fam]
        if bat:
            peers = _peer_cached(("gs-bat-peers", peer_mf, tuple(sorted(peer_params.items())), settle),
                            lambda: _bat_peers(db, peer_mf, dict(peer_params), settle, PEER_MIN_BALLS[fam]))
            bat_traits = gs.trait_percentiles(gs.batting_peer_metrics(_own_bat_row(bat)), peers["metrics"], gs.BAT_TRAITS, limited)
            bat["peer_group"] = {"players": len(peers["metrics"]), "min_balls": peers["min_balls"]}
        if bowl:
            peers = _peer_cached(("gs-bowl-peers", peer_mf, tuple(sorted(peer_params.items()))),
                            lambda: _bowl_peers(db, peer_mf, dict(peer_params), PEER_MIN_BALLS[fam]))
            bowl_traits = gs.trait_percentiles(gs.bowling_peer_metrics(_own_bowl_row(bowl)), peers["metrics"], gs.BOWL_TRAITS, limited)
            bowl["peer_group"] = {"players": len(peers["metrics"]), "min_balls": peers["min_balls"]}
    else:
        peer_note = "Choose a format to benchmark against peers — percentiles are only meaningful within one format."

    bat_ins = gs.batting_insights(bat, bat_traits) if bat else []
    bowl_ins = gs.bowling_insights(bowl, bowl_traits) if bowl else []
    if bat:
        bat["traits"] = bat_traits
        bat["archetype"] = gs.batting_archetype(bat_traits, bat, fam)
        bat["insights"] = bat_ins
    if bowl:
        bowl["traits"] = bowl_traits
        bowl["archetype"] = gs.bowling_archetype(bowl_traits, bowl, fam)
        bowl["insights"] = bowl_ins
    return {
        "player_id": player_id,
        "filters": {"format": fmt, "gender": gender, "competition": competition, "start_year": start_year,
                    "end_year": end_year, "season": season, "venue_id": venue_id, "vs_team_id": vs_team_id},
        "format_family": fam,
        "peer_note": peer_note,
        "batting": bat,
        "bowling": bowl,
        "plan": gs.tactical_plan(bat_ins, bowl_ins, bat, bowl),
        "method_note": ("Built from ball-by-ball deliveries. Percentiles compare against every player in the same format, gender, "
                        "competition and years with a minimum sample; venue and opponent filters narrow only this player's sample. "
                        "Bowler types come from stored bowling styles, so balls from unclassified bowlers are reported separately."),
    }


def _load_innings(db: Session, params: dict, mf: str, opp: str, who: str, bowler_extras: bool) -> List[dict]:
    """Every delivery of every innings the player took part in (whole innings, so arrival state and batting order are known)."""
    scoped = f"""
        SELECT mi.id, mi.match_id, mi.innings_number, m.match_format,
               CASE WHEN m.winner_id IS NULL THEN NULL ELSE m.winner_id = mi.batting_team_id END AS won
        FROM match_innings mi JOIN matches m ON m.id = mi.match_id
        WHERE mi.is_super_over = FALSE AND {mf} {opp}
          AND mi.id = ANY(ARRAY(SELECT DISTINCT d.innings_id FROM deliveries d WHERE {who}))"""
    inns = {r["id"]: {"innings_id": r["id"], "match_id": r["match_id"], "innings_number": r["innings_number"],
                      "match_format": r["match_format"], "won": r["won"], "deliveries": []}
            for r in _rows(db, scoped, params)}
    if not inns:
        return []
    p = {**params, "ids": list(inns)}
    rows = _rows(db, """
        SELECT d.id, d.innings_id, d.over_number, d.delivery_sequence, d.batter_id, d.non_striker_id, d.bowler_id,
               d.batter_runs, d.total_runs, d.bowling_runs, d.is_ball_faced_by_batter, d.is_legal_ball,
               d.is_boundary_four, d.is_boundary_six, d.phase
        FROM deliveries d WHERE d.innings_id = ANY(:ids)
        ORDER BY d.innings_id, d.over_number, d.delivery_sequence""", p)
    wk: Dict[str, list] = defaultdict(list)
    for w in _rows(db, """
        SELECT w.delivery_id, w.player_out_id, w.dismissal_type, w.is_batter_dismissed, w.is_bowler_wicket
        FROM wickets w JOIN deliveries d ON d.id = w.delivery_id WHERE d.innings_id = ANY(:ids)""", p):
        wk[w["delivery_id"]].append({"player_out": w["player_out_id"], "type": (w["dismissal_type"] or "").lower(),
                                     "batter_dismissed": w["is_batter_dismissed"], "bowler_wicket": w["is_bowler_wicket"]})
    ex: Dict[str, set] = defaultdict(set)
    if bowler_extras:
        for e in _rows(db, """
            SELECT e.delivery_id, e.extra_type FROM delivery_extras e JOIN deliveries d ON d.id = e.delivery_id
            WHERE d.innings_id = ANY(:ids) AND d.bowler_id = :pid""", p):
            ex[e["delivery_id"]].add(e["extra_type"])
    for r in rows:
        inns[r["innings_id"]]["deliveries"].append({
            "over": r["over_number"], "seq": r["delivery_sequence"], "batter": r["batter_id"],
            "non_striker": r["non_striker_id"], "bowler": r["bowler_id"], "batter_runs": r["batter_runs"],
            "total_runs": r["total_runs"], "bowling_runs": r["bowling_runs"], "faced": r["is_ball_faced_by_batter"],
            "legal": r["is_legal_ball"], "four": r["is_boundary_four"], "six": r["is_boundary_six"], "phase": r["phase"],
            "wickets": wk.get(r["id"], []), "extras": ex.get(r["id"], set()),
        })
    return list(inns.values())


def _own_bat_row(p: dict) -> dict:
    t, ph = p["totals"], {r["phase"]: r for r in p["phases"]}
    mix = {m["shot"]: m for m in p["scoring_mix"]["shots"]}
    return {"balls": t["balls"], "runs": t["runs"], "fours": t["fours"], "sixes": t["sixes"], "dots": t["dots"],
            "dismissals": t["dismissals"],
            "rotation": sum(mix[k]["balls"] for k in ("Singles", "Twos", "Threes")),
            "start_balls": p["tempo"]["start"]["balls"], "start_runs": p["tempo"]["start"]["runs"],
            "pp_balls": ph.get("powerplay", {}).get("balls"), "pp_runs": ph.get("powerplay", {}).get("runs"),
            "death_balls": ph.get("death", {}).get("balls"), "death_runs": ph.get("death", {}).get("runs")}


def _own_bowl_row(p: dict) -> dict:
    t, ph = p["totals"], {r["phase"]: r for r in p["phases"]}
    boundaries = round((t["boundary_percentage"] or 0) * t["legal_balls"] / 100)
    dots = round((t["dot_percentage"] or 0) * t["legal_balls"] / 100)
    return {"legal": t["legal_balls"], "runs": t["runs"], "wickets": t["wickets"], "dots": dots, "boundaries": boundaries,
            "illegal": p["discipline"]["wides"] + p["discipline"]["no_balls"],
            "pp_legal": ph.get("powerplay", {}).get("legal_balls"), "pp_runs": ph.get("powerplay", {}).get("runs"),
            "death_legal": ph.get("death", {}).get("legal_balls"), "death_runs": ph.get("death", {}).get("runs")}


def _bat_peers(db: Session, mf: str, params: dict, settle: int, min_balls: int) -> dict:
    params["settle"] = settle
    rows = _rows(db, f"""
    WITH b AS (
        SELECT d.batter_id, d.phase, d.batter_runs, d.is_boundary_four AS f, d.is_boundary_six AS s,
               ROW_NUMBER() OVER (PARTITION BY d.innings_id, d.batter_id ORDER BY d.over_number, d.delivery_sequence) AS n
        FROM deliveries d
        WHERE d.innings_id = ANY(ARRAY({_scope_innings(mf)})) AND d.is_ball_faced_by_batter
    )
    SELECT batter_id AS player_id, COUNT(*) AS balls, SUM(batter_runs) AS runs,
           SUM(CASE WHEN f THEN 1 ELSE 0 END) AS fours, SUM(CASE WHEN s THEN 1 ELSE 0 END) AS sixes,
           SUM(CASE WHEN batter_runs = 0 THEN 1 ELSE 0 END) AS dots,
           SUM(CASE WHEN batter_runs BETWEEN 1 AND 3 THEN 1 ELSE 0 END) AS rotation,
           SUM(CASE WHEN n <= :settle THEN 1 ELSE 0 END) AS start_balls,
           SUM(CASE WHEN n <= :settle THEN batter_runs ELSE 0 END) AS start_runs,
           SUM(CASE WHEN phase = 'powerplay' THEN 1 ELSE 0 END) AS pp_balls,
           SUM(CASE WHEN phase = 'powerplay' THEN batter_runs ELSE 0 END) AS pp_runs,
           SUM(CASE WHEN phase = 'death' THEN 1 ELSE 0 END) AS death_balls,
           SUM(CASE WHEN phase = 'death' THEN batter_runs ELSE 0 END) AS death_runs
    FROM b GROUP BY batter_id HAVING COUNT(*) >= :floor""", {**params, "floor": max(60, min_balls // 4)})
    outs = {r["player_id"]: r["n"] for r in _rows(db, f"""
        SELECT w.player_out_id AS player_id, COUNT(*) AS n FROM wickets w JOIN deliveries d ON d.id = w.delivery_id
        WHERE d.innings_id = ANY(ARRAY({_scope_innings(mf)})) AND w.is_batter_dismissed
          AND lower(w.dismissal_type) NOT IN ('retired hurt', 'retired not out')
        GROUP BY 1""", params)}
    floor = _choose_floor([r["balls"] for r in rows], min_balls)
    metrics = [gs.batting_peer_metrics({**r, "dismissals": outs.get(r["player_id"], 0)}) for r in rows if r["balls"] >= floor]
    return {"metrics": metrics, "min_balls": floor}


def _bowl_peers(db: Session, mf: str, params: dict, min_balls: int) -> dict:
    rows = _rows(db, f"""
    SELECT d.bowler_id AS player_id,
           SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS legal, SUM(d.bowling_runs) AS runs,
           SUM(CASE WHEN d.is_legal_ball AND d.bowling_runs = 0 THEN 1 ELSE 0 END) AS dots,
           SUM(CASE WHEN d.is_boundary_four OR d.is_boundary_six THEN 1 ELSE 0 END) AS boundaries,
           SUM(CASE WHEN d.is_legal_ball THEN 0 ELSE 1 END) AS illegal,
           SUM(CASE WHEN d.phase = 'powerplay' AND d.is_legal_ball THEN 1 ELSE 0 END) AS pp_legal,
           SUM(CASE WHEN d.phase = 'powerplay' THEN d.bowling_runs ELSE 0 END) AS pp_runs,
           SUM(CASE WHEN d.phase = 'death' AND d.is_legal_ball THEN 1 ELSE 0 END) AS death_legal,
           SUM(CASE WHEN d.phase = 'death' THEN d.bowling_runs ELSE 0 END) AS death_runs
    FROM deliveries d
    WHERE d.innings_id = ANY(ARRAY({_scope_innings(mf)}))
    GROUP BY d.bowler_id HAVING SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) >= :floor""",
                 {**params, "floor": max(60, min_balls // 4)})
    wk = {r["player_id"]: r["n"] for r in _rows(db, f"""
        SELECT d.bowler_id AS player_id, COUNT(*) AS n FROM wickets w JOIN deliveries d ON d.id = w.delivery_id
        WHERE d.innings_id = ANY(ARRAY({_scope_innings(mf)})) AND w.is_bowler_wicket GROUP BY 1""", params)}
    floor = _choose_floor([r["legal"] for r in rows], min_balls)
    metrics = [gs.bowling_peer_metrics({**r, "wickets": wk.get(r["player_id"], 0)}) for r in rows if r["legal"] >= floor]
    return {"metrics": metrics, "min_balls": floor}


def _scope_innings(mf: str) -> str:
    return f"SELECT mi.id FROM match_innings mi JOIN matches m ON m.id = mi.match_id WHERE {mf} AND mi.is_super_over = FALSE"


def _choose_floor(samples: List[int], preferred: int) -> int:
    """Use the preferred minimum sample unless that leaves too few peers (e.g. a single season)."""
    floor = preferred
    while floor > 60 and sum(1 for s in samples if s >= floor) < 40:
        floor //= 2
    return max(floor, 60)
