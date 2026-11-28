"""Deterministic records engine shared by Records Explorer and Advanced Player Search.

Data path (no separate statistics store):

``canonical_matches``                one row per real match (dedupes sources) + coverage class
  ├─ ball-by-ball layer             ``scouting_bat_innings`` / ``scouting_bowl_innings`` (persisted per
  │                                 player-innings from deliveries, super overs excluded) and
  │                                 ``wickets`` -> ``deliveries`` for fielding
  ├─ scorecard layer                ``scorecard_batting`` / ``scorecard_bowling`` (validated innings only)
  └─ ``match_appearances``          playing XIs, so a match counts even if the player did not bat or bowl

Precedence per (canonical match, innings, player) follows ``app.hybrid.reconcile``:
complete ball-by-ball wins; when delivery data is partial or absent a validated
scorecard is used; scorecards that disagree leave the value unresolved (NULL).
Unknown values are never treated as zero: every component is summed only over
the innings that carry it, and the response says how many innings that was.

Filters are applied in SQL, aggregation happens in SQL, and the rows that come
back (one per player, or per player and split group) are ranked here.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.analytics.player_roles import classify_player_role
from app.hybrid import coverage as cov
from app.records import catalog, geography
from app.records.catalog import BATTING, BOWLING, FIELDING, INNINGS, MATCH, PLAYER
from app.records.query import Filters, RecordQuery
from app.services import player_search

logger = logging.getLogger(__name__)

# Query format -> canonical format classes (scorecard sources may use FIRST_CLASS / LIST_A).
FORMAT_CLASSES = {"Test": ["TEST"], "ODI": ["ODI"], "T20I": ["T20I"], "T20": ["T20_DOMESTIC"],
                  "ODM": ["ONE_DAY", "LIST_A"], "MDM": ["MULTI_DAY", "FIRST_CLASS"]}
CLASS_LABEL_SQL = ("CASE cm.format_class WHEN 'TEST' THEN 'Test' WHEN 'ODI' THEN 'ODI' WHEN 'T20I' THEN 'T20I' "
                   "WHEN 'T20_DOMESTIC' THEN 'T20' WHEN 'ONE_DAY' THEN 'ODM' WHEN 'LIST_A' THEN 'ODM' ELSE 'MDM' END")
INTL_CLASSES = ("TEST", "ODI", "T20I")
COUNTED_SCORECARD = ("validated", "insufficient_fields")   # same rule as app.hybrid.career

# Where the source itself is known to be thin (docs/HYBRID_DATA_ARCHITECTURE.md §1 audit). Men's only:
# Cricsheet has 1-24 men's Tests a year for 2001-2005 against ~40-50 played, and ODIs ramp up in 2003.
DENSE_FROM = {("TEST", "male"): date(2006, 1, 1), ("ODI", "male"): date(2003, 1, 1)}
# A first recorded match this close to the start of a format's data suggests the career began earlier.
PRE_COVERAGE_WINDOW = timedelta(days=365)

_lock = threading.Lock()
_cache: "OrderedDict[str, dict]" = OrderedDict()
_profiles: Dict[tuple, dict] = {}
_coverage_starts: Dict[tuple, date] = {}
_MAX = 128


def clear_cache() -> None:
    with _lock:
        _cache.clear()
        _profiles.clear()
        _coverage_starts.clear()


# ============================================================================ SQL building

class _Params(dict):
    def add(self, value) -> str:
        key = f"p{len(self)}"
        self[key] = value
        return f":{key}"


def _lower_list(values: Iterable[str]) -> List[str]:
    return sorted({v.strip().casefold() for v in values if v and v.strip()})


def _format_classes(formats: Iterable[str]) -> List[str]:
    out: List[str] = []
    for f in formats:
        out.extend(FORMAT_CLASSES[f])
    return out


def _match_where(q: RecordQuery, p: _Params) -> str:
    f = q.filters
    w = [f"c.gender = {p.add(f.gender)}", f"c.format_class = ANY({p.add(_format_classes(f.formats))})"]
    if f.date_from:
        w.append(f"c.start_date >= {p.add(f.date_from)}")
    if f.date_to:
        w.append(f"c.start_date <= {p.add(f.date_to)}")
    if f.venue_ids:
        w.append(f"c.venue_id = ANY({p.add(list(f.venue_ids))})")
    if f.tournament_ids:
        w.append(f"c.tournament_id = ANY({p.add(list(f.tournament_ids))})")
    if f.tournament_query:
        w.append(f"COALESCE(tn.name, c.competition_name, '') ILIKE {p.add('%' + f.tournament_query.strip() + '%')}")
    countries = geography.resolve_countries(f.venue_countries, f.venue_groups)
    if countries:
        w.append(f"{geography.sql_norm('COALESCE(v.country, c.country)')} = ANY({p.add(countries)})")
    if f.seasons:
        w.append(f"c.season = ANY({p.add(list(f.seasons))})")
    if f.tournament_sizes:
        sizes = {"two": "n = 2", "three_four": "n BETWEEN 3 AND 4", "five_plus": "n >= 5"}
        cond = " OR ".join(sizes[x] for x in f.tournament_sizes)
        w.append(f"""c.tournament_id IN (
            SELECT tournament_id FROM (
                SELECT tournament_id, COUNT(DISTINCT team) AS n FROM (
                    SELECT tournament_id, team1_name AS team FROM canonical_matches
                    UNION ALL SELECT tournament_id, team2_name FROM canonical_matches) z
                WHERE tournament_id IS NOT NULL AND team IS NOT NULL GROUP BY 1) ts
            WHERE {cond})""")
    if f.involving_player_ids:
        w.append(f"EXISTS (SELECT 1 FROM match_appearances ia WHERE ia.canonical_match_id = c.id "
                 f"AND ia.player_id = ANY({p.add(list(f.involving_player_ids))}))")
    return " AND ".join(w)


def _side_where(q: RecordQuery, p: _Params) -> str:
    f = q.filters
    w = ["TRUE"]
    if f.nationality:
        # International formats: the side represented. Elsewhere the player's nationality decides (fact level).
        w.append(f"(format_class <> ALL({p.add(list(INTL_CLASSES))}) OR lower(team_name) = ANY({p.add(_lower_list(f.nationality))}))")
    if f.exclude_nationality:
        w.append(f"(format_class <> ALL({p.add(list(INTL_CLASSES))}) OR lower(team_name) <> ALL({p.add(_lower_list(f.exclude_nationality))}))")
    if f.teams:
        w.append(f"lower(team_name) = ANY({p.add(_lower_list(f.teams))})")
    if f.opposition:
        w.append(f"lower(opp_name) = ANY({p.add(_lower_list(f.opposition))})")
    if f.venue_relation:
        w.append(f"relation = ANY({p.add(list(f.venue_relation))})")
    if f.results:
        w.append(f"result = ANY({p.add(list(f.results))})")
    if f.toss:
        w.append(f"toss_result = {p.add(f.toss)}")
    if f.bat_first:
        w.append(f"batted_first = {p.add(f.bat_first)}")
    return " AND ".join(w)


def _player_where(q: RecordQuery, p: _Params, alias: str, allowed: Optional[List[str]]) -> str:
    f = q.filters
    w = []
    if f.player_ids:
        w.append(f"{alias}.player_id = ANY({p.add(list(f.player_ids))})")
    if allowed is not None:
        w.append(f"{alias}.player_id = ANY({p.add(allowed)})")
    if f.nationality:
        w.append(f"(s.format_class = ANY({p.add(list(INTL_CLASSES))}) OR lower(nat.nationality) = ANY({p.add(_lower_list(f.nationality))}))")
    if f.exclude_nationality:
        # Domestic cricket: a player with no recorded nationality cannot be shown to be from the excluded country.
        w.append(f"(s.format_class = ANY({p.add(list(INTL_CLASSES))}) OR nat.nationality IS NULL "
                 f"OR lower(nat.nationality) <> ALL({p.add(_lower_list(f.exclude_nationality))}))")
    age = _age_where(q, p, alias)
    if age:
        w.append(age)
    return (" AND " + " AND ".join(w)) if w else ""


def _age_where(q: RecordQuery, p: _Params, alias: str) -> str:
    """Age in whole years at the start of the match. Players with no recorded date of birth never match."""
    f = q.filters
    if f.age_from is None and f.age_to is None:
        return ""
    cond = []
    if f.age_from is not None:
        cond.append(f"s.start_date >= dob.d + make_interval(years => {p.add(f.age_from)})")
    if f.age_to is not None:
        cond.append(f"s.start_date < dob.d + make_interval(years => {p.add(f.age_to + 1)})")
    return f"EXISTS (SELECT 1 FROM dob WHERE dob.player_id = {alias}.player_id AND {' AND '.join(cond)})"


_NAT_CTE = """nat AS (
    SELECT DISTINCT ON (player_id) player_id, attribute_value AS nationality FROM player_attributes
    WHERE attribute_type = 'nationality' AND attribute_value <> 'Unknown'
    ORDER BY player_id, CASE confidence WHEN 'high' THEN 3 WHEN 'medium' THEN 2 WHEN 'low' THEN 1 ELSE 0 END DESC, updated_at DESC
),
dob AS (
    SELECT DISTINCT ON (player_id) player_id, attribute_value::date AS d FROM player_attributes
    WHERE attribute_type = 'date_of_birth' AND attribute_value ~ '^\\d{4}-\\d{2}-\\d{2}$'
    ORDER BY player_id, CASE confidence WHEN 'high' THEN 3 WHEN 'medium' THEN 2 WHEN 'low' THEN 1 ELSE 0 END DESC, updated_at DESC
)"""


def _base_ctes(q: RecordQuery, p: _Params, db: Optional[Session] = None) -> str:
    """``cm`` (filtered canonical matches) and ``s`` (one row per match side passing side filters)."""
    norm_v = geography.sql_norm("COALESCE(v.country, c.country)")
    return f"""
cm AS (
    SELECT c.id AS cid, c.match_id, c.start_date, c.format_class, c.coverage_status, c.venue_id, c.season,
           c.toss_winner_name, c.toss_decision,
           COALESCE(v.canonical_name, v.name, c.venue_name) AS venue_name,
           COALESCE(v.country, c.country) AS venue_country_raw, {norm_v} AS venue_c,
           c.team1_id, c.team2_id, c.team1_name, c.team2_name, c.winner_name, c.result_type,
           COALESCE(tn.name, c.competition_name) AS tournament,
           CASE WHEN t1.country_confidence = 'high' THEN {geography.sql_norm('t1.country')} END AS t1_c,
           CASE WHEN t2.country_confidence = 'high' THEN {geography.sql_norm('t2.country')} END AS t2_c
    FROM canonical_matches c
    LEFT JOIN venues v ON v.id = c.venue_id
    LEFT JOIN tournaments tn ON tn.id = c.tournament_id
    LEFT JOIN teams t1 ON t1.id = c.team1_id
    LEFT JOIN teams t2 ON t2.id = c.team2_id
    WHERE {_match_where(q, p)}
),
sides AS (
    SELECT cm.*, x.side,
           CASE x.side WHEN 1 THEN cm.team1_id ELSE cm.team2_id END AS team_id,
           CASE x.side WHEN 1 THEN cm.team1_name ELSE cm.team2_name END AS team_name,
           CASE x.side WHEN 1 THEN cm.team2_name ELSE cm.team1_name END AS opp_name,
           CASE x.side WHEN 1 THEN cm.t1_c ELSE cm.t2_c END AS own_c,
           CASE x.side WHEN 1 THEN cm.t2_c ELSE cm.t1_c END AS opp_c
    FROM cm CROSS JOIN (VALUES (1), (2)) AS x(side)
),
s AS (
    SELECT sides.*,
        CASE WHEN venue_c IS NULL OR (own_c IS NULL AND opp_c IS NULL) THEN 'unclassified'
             WHEN own_c = venue_c THEN 'home'
             WHEN opp_c = venue_c THEN 'away'
             WHEN own_c IS NOT NULL AND opp_c IS NOT NULL THEN 'neutral'
             ELSE 'unclassified' END AS relation,
        CASE WHEN result_type = 'draw' THEN 'drawn' WHEN result_type = 'tie' THEN 'tied'
             WHEN result_type IN ('no result', 'abandoned') THEN 'no_result'
             WHEN winner_name IS NULL THEN NULL
             WHEN winner_name = team_name THEN 'won' ELSE 'lost' END AS result,
        CASE WHEN toss_winner_name IS NULL THEN NULL WHEN toss_winner_name = team_name THEN 'won' ELSE 'lost' END AS toss_result,
        CASE WHEN toss_winner_name IS NULL OR toss_decision NOT IN ('bat', 'field') THEN NULL
             WHEN (toss_winner_name = team_name) = (toss_decision = 'bat') THEN 'batting_first'
             ELSE 'fielding_first' END AS batted_first
    FROM sides
),
sf AS (SELECT * FROM s WHERE {_side_where(q, p)}),
{_NAT_CTE}{_span_cte(q, p, db)}"""


def _span_cte(q: RecordQuery, p: _Params, db: Optional[Session]) -> str:
    """First and last recorded match per player in the selected formats (for debut / last-match filters).

    A first recorded match within a year of the start of the data is not treated as a debut: the career
    almost certainly began before the source does (same rule as the pre-coverage row flag)."""
    if not q.filters.career_match:
        return ""
    debut_floor = None
    if db is not None and "debut" in q.filters.career_match:
        floors = []
        for fc in _format_classes(q.filters.formats):
            start = _coverage_start(db, fc, q.filters.gender)
            if start:
                # In the thin early years most matches are missing, so a first appearance there proves nothing.
                floors.append(max(start + PRE_COVERAGE_WINDOW, DENSE_FROM.get((fc, q.filters.gender), start)))
        if floors:
            debut_floor = max(floors)
    first_expr = (f"CASE WHEN MIN(c.start_date) > {p.add(debut_floor)} THEN MIN(c.start_date) END"
                  if debut_floor else "MIN(c.start_date)")
    return f""",
span AS (
    SELECT a.player_id, {first_expr} AS first_d, MAX(c.start_date) AS last_d
    FROM match_appearances a JOIN canonical_matches c ON c.id = a.canonical_match_id
    WHERE c.gender = {p.add(q.filters.gender)} AND c.format_class = ANY({p.add(_format_classes(q.filters.formats))})
    GROUP BY 1
)"""


def _career_where(q: RecordQuery, alias: str) -> str:
    cm_ = q.filters.career_match
    if not cm_:
        return ""
    parts = []
    if "debut" in cm_:
        parts.append("s.start_date = sp.first_d")
    if "last" in cm_:
        parts.append("s.start_date = sp.last_d")
    return f" AND EXISTS (SELECT 1 FROM span sp WHERE sp.player_id = {alias}.player_id AND ({' OR '.join(parts)}))"


DISMISSAL_SQL = ("CASE WHEN dismissal_type IN ('caught', 'bowled', 'lbw', 'run out', 'stumped', 'caught and bowled', "
                 "'hit wicket') THEN dismissal_type WHEN is_out THEN 'other' END")


def _batting_conditions(q: RecordQuery, p: _Params) -> str:
    """Conditions on the batting innings itself (Statsguru's position / runs / dismissal filters)."""
    f = q.filters
    w = []
    if f.batting_position_from:
        w.append(f"batting_position >= {p.add(f.batting_position_from)}")
    if f.batting_position_to:
        w.append(f"batting_position <= {p.add(f.batting_position_to)}")
    if f.runs_from is not None:
        w.append(f"runs >= {p.add(f.runs_from)}")
    if f.runs_to is not None:
        w.append(f"runs <= {p.add(f.runs_to)}")
    if f.dismissed == "out":
        w.append("is_out")
    elif f.dismissed == "not_out":
        w.append("is_out IS FALSE")
    if f.dismissal_types:
        w.append(f"{DISMISSAL_SQL} = ANY({p.add(list(f.dismissal_types))})")
    return " AND ".join(w) if w else "TRUE"


def _fact_filtered(q: RecordQuery, discipline: str) -> bool:
    """True when filters select individual innings, so a match counts only through a matching innings."""
    return bool(q.filters.innings_numbers) or (discipline == BATTING and q.filters.batting_conditions())


def _early_players(q: RecordQuery, p: _Params, col: str, allowed) -> str:
    """Restrict a base scan to the requested players as early as possible (player search, attribute filters)."""
    ids = list(q.filters.player_ids) or (allowed if allowed is not None and len(allowed) < 5000 else None)
    return f" AND {col} = ANY({p.add(ids)})" if ids is not None else ""


def _innings_where(q: RecordQuery, p: _Params, col: str) -> str:
    if not q.filters.innings_numbers:
        return ""
    return f" AND {col} = ANY({p.add(list(q.filters.innings_numbers))})"


def _bat_facts(q: RecordQuery, p: _Params, allowed, conditions: bool = True) -> str:
    inn = _innings_where(q, p, "x.innings_number")
    pw = _player_where(q, p, "x", allowed) + _career_where(q, "x")
    cond = _batting_conditions(q, p) if conditions else "TRUE"
    return f"""
bb_bat AS (
    SELECT b.player_id, cm.cid, b.innings_number,
           CASE WHEN b.team_id = cm.team1_id THEN 1 WHEN b.team_id = cm.team2_id THEN 2 END AS side,
           b.runs, b.balls, b.fours, b.sixes, b.dismissed AS is_out, cm.coverage_status,
           b.batting_position, b.dismissal_type
    FROM scouting_bat_innings b JOIN cm ON cm.match_id = b.match_id
    WHERE b.gender = {p.add(q.filters.gender)} AND b.match_format = ANY({p.add(list(q.filters.formats))}){_early_players(q, p, "b.player_id", allowed)}
),
sc_bat AS (
    SELECT sb.player_id, sb.canonical_match_id AS cid, si.innings_number,
           CASE WHEN MIN(si.batting_team_id) = MIN(cm.team1_id) OR MIN(si.batting_team_name) = MIN(cm.team1_name) THEN 1
                WHEN MIN(si.batting_team_id) = MIN(cm.team2_id) OR MIN(si.batting_team_name) = MIN(cm.team2_name) THEN 2 END AS side,
           CASE WHEN COUNT(DISTINCT sb.runs) = 1 THEN MIN(sb.runs) END AS runs,
           CASE WHEN COUNT(DISTINCT sb.balls_faced) = 1 THEN MIN(sb.balls_faced) END AS balls,
           CASE WHEN COUNT(DISTINCT sb.fours) = 1 THEN MIN(sb.fours) END AS fours,
           CASE WHEN COUNT(DISTINCT sb.sixes) = 1 THEN MIN(sb.sixes) END AS sixes,
           CASE WHEN COUNT(DISTINCT sb.is_out) = 1 THEN bool_or(sb.is_out) END AS is_out,
           MIN(cm.coverage_status) AS coverage_status,
           CASE WHEN COUNT(DISTINCT sb.batting_position) = 1 THEN MIN(sb.batting_position) END AS batting_position,
           CASE WHEN COUNT(DISTINCT sb.dismissal_type) = 1 THEN MIN(lower(sb.dismissal_type)) END AS dismissal_type
    FROM scorecard_batting sb JOIN scorecard_innings si ON si.id = sb.scorecard_innings_id
    JOIN cm ON cm.cid = sb.canonical_match_id
    WHERE sb.player_id IS NOT NULL AND NOT sb.did_not_bat
      AND si.validation_status = ANY({p.add(list(COUNTED_SCORECARD))})
    GROUP BY sb.player_id, sb.canonical_match_id, si.innings_number
),
bat_merged AS (
    SELECT COALESCE(bb.player_id, sc.player_id) AS player_id, COALESCE(bb.cid, sc.cid) AS cid,
           COALESCE(bb.innings_number, sc.innings_number) AS innings_number,
           COALESCE(bb.side, sc.side) AS side,
           (sc.cid IS NOT NULL AND (bb.cid IS NULL OR bb.coverage_status <> '{cov.FULL}')) AS use_sc,
           bb.runs AS bb_runs, bb.balls AS bb_balls, bb.fours AS bb_fours, bb.sixes AS bb_sixes, bb.is_out AS bb_out,
           sc.runs AS sc_runs, sc.balls AS sc_balls, sc.fours AS sc_fours, sc.sixes AS sc_sixes, sc.is_out AS sc_out,
           bb.batting_position AS bb_pos, sc.batting_position AS sc_pos,
           bb.dismissal_type AS bb_dis, sc.dismissal_type AS sc_dis
    FROM bb_bat bb FULL OUTER JOIN sc_bat sc
      ON sc.cid = bb.cid AND sc.innings_number = bb.innings_number AND sc.player_id = bb.player_id
),
bat_all AS (
    SELECT x.player_id, x.cid, x.innings_number, s.side, s.start_date, s.format_class, s.coverage_status,
           s.venue_name, s.venue_country_raw, s.relation, s.team_name, s.opp_name, s.tournament, s.season,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_pos, x.bb_pos) ELSE x.bb_pos END AS batting_position,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_dis, x.bb_dis) ELSE x.bb_dis END AS dismissal_type,
           CASE WHEN x.use_sc THEN 'scorecard' ELSE 'ball_by_ball' END AS provenance,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_runs, x.bb_runs) ELSE x.bb_runs END AS runs,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_balls, x.bb_balls) ELSE x.bb_balls END AS balls,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_fours, x.bb_fours) ELSE x.bb_fours END AS fours,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_sixes, x.bb_sixes) ELSE x.bb_sixes END AS sixes,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_out, x.bb_out) ELSE x.bb_out END AS is_out,
           s.match_id
    FROM bat_merged x JOIN sf s ON s.cid = x.cid AND s.side = x.side
    LEFT JOIN nat ON nat.player_id = x.player_id
    WHERE TRUE{inn}{pw}
),
bat AS (SELECT * FROM bat_all WHERE {cond})"""


def _bowl_facts(q: RecordQuery, p: _Params, allowed) -> str:
    inn = _innings_where(q, p, "x.innings_number")
    pw = _player_where(q, p, "x", allowed) + _career_where(q, "x")
    return f"""
bb_bowl AS (
    SELECT b.player_id, cm.cid, b.innings_number,
           CASE WHEN b.team_id = cm.team1_id THEN 1 WHEN b.team_id = cm.team2_id THEN 2 END AS side,
           b.legal_balls, b.runs AS runs_conceded, b.wickets, b.maidens, b.dots, cm.coverage_status
    FROM scouting_bowl_innings b JOIN cm ON cm.match_id = b.match_id
    WHERE b.gender = {p.add(q.filters.gender)} AND b.match_format = ANY({p.add(list(q.filters.formats))}){_early_players(q, p, "b.player_id", allowed)}
),
sc_bowl AS (
    SELECT sb.player_id, sb.canonical_match_id AS cid, si.innings_number,
           -- the bowler fields for the side that is not batting
           CASE WHEN MIN(si.batting_team_id) = MIN(cm.team1_id) OR MIN(si.batting_team_name) = MIN(cm.team1_name) THEN 2
                WHEN MIN(si.batting_team_id) = MIN(cm.team2_id) OR MIN(si.batting_team_name) = MIN(cm.team2_name) THEN 1 END AS side,
           CASE WHEN COUNT(DISTINCT sb.legal_balls) = 1 THEN MIN(sb.legal_balls) END AS legal_balls,
           CASE WHEN COUNT(DISTINCT sb.runs_conceded) = 1 THEN MIN(sb.runs_conceded) END AS runs_conceded,
           CASE WHEN COUNT(DISTINCT sb.wickets) = 1 THEN MIN(sb.wickets) END AS wickets,
           CASE WHEN COUNT(DISTINCT sb.maidens) = 1 THEN MIN(sb.maidens) END AS maidens,
           MIN(cm.coverage_status) AS coverage_status
    FROM scorecard_bowling sb JOIN scorecard_innings si ON si.id = sb.scorecard_innings_id
    JOIN cm ON cm.cid = sb.canonical_match_id
    WHERE sb.player_id IS NOT NULL AND si.validation_status = ANY({p.add(list(COUNTED_SCORECARD))})
    GROUP BY sb.player_id, sb.canonical_match_id, si.innings_number
),
bowl_merged AS (
    SELECT COALESCE(bb.player_id, sc.player_id) AS player_id, COALESCE(bb.cid, sc.cid) AS cid,
           COALESCE(bb.innings_number, sc.innings_number) AS innings_number, COALESCE(bb.side, sc.side) AS side,
           (sc.cid IS NOT NULL AND (bb.cid IS NULL OR bb.coverage_status <> '{cov.FULL}')) AS use_sc,
           bb.legal_balls AS bb_legal, bb.runs_conceded AS bb_runs, bb.wickets AS bb_wkts, bb.maidens AS bb_mdns,
           bb.dots AS bb_dots, sc.legal_balls AS sc_legal, sc.runs_conceded AS sc_runs, sc.wickets AS sc_wkts,
           sc.maidens AS sc_mdns
    FROM bb_bowl bb FULL OUTER JOIN sc_bowl sc
      ON sc.cid = bb.cid AND sc.innings_number = bb.innings_number AND sc.player_id = bb.player_id
),
bowl AS (
    SELECT x.player_id, x.cid, x.innings_number, s.side, s.start_date, s.format_class, s.coverage_status,
           s.venue_name, s.venue_country_raw, s.relation, s.team_name, s.opp_name, s.tournament, s.match_id, s.season,
           CASE WHEN x.use_sc THEN 'scorecard' ELSE 'ball_by_ball' END AS provenance,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_legal, x.bb_legal) ELSE x.bb_legal END AS legal_balls,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_runs, x.bb_runs) ELSE x.bb_runs END AS runs_conceded,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_wkts, x.bb_wkts) ELSE x.bb_wkts END AS wickets,
           CASE WHEN x.use_sc THEN COALESCE(x.sc_mdns, x.bb_mdns) ELSE x.bb_mdns END AS maidens,
           CASE WHEN x.use_sc THEN NULL ELSE x.bb_dots END AS dots
    FROM bowl_merged x JOIN sf s ON s.cid = x.cid AND s.side = x.side
    LEFT JOIN nat ON nat.player_id = x.player_id
    WHERE TRUE{inn}{pw}
)"""


def _field_facts(q: RecordQuery, p: _Params, allowed) -> str:
    inn = _innings_where(q, p, "x.innings_number")
    pw = _player_where(q, p, "x", allowed) + _career_where(q, "x")
    # Fielding exists only in delivery data (scorecard rows carry no fielder ids); the persisted
    # ``scouting_field_innings`` credits caught-and-bowled to the bowler (Cricsheet names no fielder).
    return f"""
fld_raw AS (
    SELECT f.player_id, cm.cid, f.innings_number,
           CASE WHEN f.batting_team_id = cm.team1_id THEN 2 WHEN f.batting_team_id = cm.team2_id THEN 1 END AS side,
           f.catches, f.stumpings, f.run_outs
    FROM scouting_field_innings f JOIN cm ON cm.match_id = f.match_id
    WHERE TRUE{_early_players(q, p, "f.player_id", allowed)}
),
fld AS (
    SELECT x.player_id, x.cid, x.innings_number, s.side, s.start_date, s.format_class, s.coverage_status,
           s.venue_country_raw, s.relation, s.team_name, s.opp_name, 'ball_by_ball' AS provenance,
           s.venue_name, s.tournament, s.season,
           x.catches, x.stumpings, x.run_outs
    FROM fld_raw x JOIN sf s ON s.cid = x.cid AND s.side = x.side
    LEFT JOIN nat ON nat.player_id = x.player_id
    WHERE x.player_id IS NOT NULL{inn}{pw}
)"""


def _appearance_facts(q: RecordQuery, p: _Params, allowed) -> str:
    pw = _player_where(q, p, "a", allowed) + _career_where(q, "a")
    return f"""
app AS (
    SELECT a.player_id, s.cid, s.side, s.start_date, s.format_class, s.venue_country_raw, s.relation,
           s.team_name, s.opp_name, s.venue_name, s.tournament, s.season
    FROM match_appearances a JOIN sf s ON s.cid = a.canonical_match_id AND s.team_name = a.team_name
    LEFT JOIN nat ON nat.player_id = a.player_id
    WHERE TRUE{pw}
)"""


_GROUP_SQL = {
    "venue_country": "CASE lower(venue_country_raw) WHEN 'wales' THEN 'England' WHEN 'usa' THEN 'United States of America' "
                     "WHEN 'united states' THEN 'United States of America' WHEN 'uae' THEN 'United Arab Emirates' "
                     "ELSE COALESCE(venue_country_raw, 'Unknown') END",
    "venue_relation": "relation",
    "opposition": "opp_name",
    "year": "extract(year FROM start_date)::int::text",
    "format": CLASS_LABEL_SQL.replace("cm.format_class", "format_class"),
    "season": "COALESCE(season, 'Unknown')",
    "tournament": "COALESCE(tournament, 'Unknown')",
    "ground": "COALESCE(venue_name, 'Unknown')",
    "team": "COALESCE(team_name, 'Unknown')",
}


def _group_expr(q: RecordQuery) -> Optional[str]:
    return None if q.aggregation == "combined" else _GROUP_SQL[q.split_by]


# ============================================================================ aggregate SQL

def _matches_cte(q: RecordQuery, discipline: str, grp: Optional[str]) -> str:
    g = f", {grp} AS grp" if grp else ", NULL::text AS grp"
    sources = {BATTING: "bat", BOWLING: "bowl", FIELDING: "fld"}
    parts = [f"SELECT player_id, cid{g} FROM {sources[discipline]}"]
    if not _fact_filtered(q, discipline):
        parts.append(f"SELECT player_id, cid{g} FROM app")
        # A player who batted or bowled appeared even if no XI is recorded. Every ball-by-ball match has
        # its XIs, so only scorecard-derived innings can add matches here.
        for other in ("bat", "bowl"):
            if other != sources[discipline]:
                parts.append(f"SELECT player_id, cid{g} FROM {other} WHERE provenance = 'scorecard'")
    return "mt AS (SELECT player_id, grp, COUNT(DISTINCT cid) AS matches FROM (" + " UNION ".join(parts) + ") u GROUP BY 1, 2)"


def _batting_sql(grp: Optional[str]) -> str:
    g = grp or "NULL::text"
    return f"""
agg AS (
    SELECT player_id, {g} AS grp,
        COUNT(*) AS innings,
        COUNT(*) FILTER (WHERE runs IS NOT NULL) AS innings_runs_known,
        COUNT(*) FILTER (WHERE is_out IS NOT NULL) AS innings_out_known,
        COUNT(*) FILTER (WHERE balls IS NOT NULL AND runs IS NOT NULL) AS innings_balls_known,
        SUM(runs) AS runs,
        SUM(runs) FILTER (WHERE is_out IS NOT NULL) AS runs_known_out,
        COUNT(*) FILTER (WHERE is_out) AS outs,
        COUNT(*) FILTER (WHERE is_out IS FALSE) AS not_outs,
        SUM(runs) FILTER (WHERE balls IS NOT NULL) AS runs_with_balls,
        SUM(balls) FILTER (WHERE runs IS NOT NULL) AS balls,
        SUM(fours) AS fours, SUM(sixes) AS sixes,
        COUNT(*) FILTER (WHERE fours IS NOT NULL AND sixes IS NOT NULL AND runs IS NOT NULL) AS innings_bnd_known,
        SUM(4 * fours + 6 * sixes) FILTER (WHERE runs IS NOT NULL) AS boundary_runs,
        SUM(runs) FILTER (WHERE fours IS NOT NULL AND sixes IS NOT NULL) AS runs_with_bnd,
        COUNT(*) FILTER (WHERE runs >= 100) AS hundreds,
        COUNT(*) FILTER (WHERE runs >= 200) AS double_hundreds,
        COUNT(*) FILTER (WHERE runs >= 300) AS triple_hundreds,
        COUNT(*) FILTER (WHERE runs BETWEEN 50 AND 99) AS fifties,
        COUNT(*) FILTER (WHERE runs >= 50) AS fifty_plus,
        COUNT(*) FILTER (WHERE runs = 0 AND is_out) AS ducks,
        MAX(runs) AS hs_runs,
        (array_agg(is_out ORDER BY runs DESC NULLS LAST, (is_out IS FALSE) DESC))[1] AS hs_out,
        COUNT(*) FILTER (WHERE provenance = 'scorecard') AS scorecard_innings,
        COUNT(DISTINCT cid) FILTER (WHERE coverage_status <> '{cov.FULL}') AS partial_matches,
        MIN(start_date) AS first_date, MAX(start_date) AS last_date,
        array_agg(DISTINCT team_name) AS teams
    FROM bat GROUP BY 1, 2
)"""


def _bowling_sql(grp: Optional[str]) -> str:
    g = grp or "NULL::text"
    return f"""
bm AS (
    SELECT player_id, {g} AS grp, cid, SUM(wickets) AS w, SUM(runs_conceded) AS r,
           bool_and(wickets IS NOT NULL AND runs_conceded IS NOT NULL) AS known, MIN(format_class) AS fc
    FROM bowl GROUP BY 1, 2, 3
),
bm_agg AS (
    SELECT player_id, grp,
        COUNT(*) FILTER (WHERE known AND w >= 10 AND fc IN ('TEST', 'MULTI_DAY', 'FIRST_CLASS')) AS ten_wickets,
        (array_agg(w || '/' || r ORDER BY w DESC, r ASC) FILTER (WHERE known AND fc IN ('TEST', 'MULTI_DAY', 'FIRST_CLASS')))[1] AS best_match,
        COUNT(*) FILTER (WHERE fc IN ('TEST', 'MULTI_DAY', 'FIRST_CLASS')) AS multi_innings_matches
    FROM bm GROUP BY 1, 2
),
agg AS (
    SELECT player_id, {g} AS grp,
        COUNT(*) AS bowl_innings,
        SUM(legal_balls) AS legal_balls_total,
        COUNT(*) FILTER (WHERE legal_balls IS NOT NULL) AS innings_balls_known,
        SUM(runs_conceded) AS runs_conceded,
        COUNT(*) FILTER (WHERE runs_conceded IS NOT NULL) AS innings_runs_known,
        SUM(wickets) AS wickets,
        COUNT(*) FILTER (WHERE wickets IS NOT NULL) AS innings_wkts_known,
        SUM(maidens) AS maidens,
        COUNT(*) FILTER (WHERE maidens IS NOT NULL) AS innings_maidens_known,
        SUM(runs_conceded) FILTER (WHERE wickets IS NOT NULL) AS runs_conceded_known,
        SUM(wickets) FILTER (WHERE runs_conceded IS NOT NULL) AS wickets_known,
        SUM(runs_conceded) FILTER (WHERE legal_balls IS NOT NULL) AS runs_with_legal,
        SUM(legal_balls) FILTER (WHERE runs_conceded IS NOT NULL) AS legal_balls,
        SUM(legal_balls) FILTER (WHERE wickets IS NOT NULL) AS legal_with_wkts,
        SUM(wickets) FILTER (WHERE legal_balls IS NOT NULL) AS wickets_with_legal,
        SUM(dots) AS dots,
        SUM(legal_balls) FILTER (WHERE dots IS NOT NULL) AS legal_balls_with_dots,
        COUNT(*) FILTER (WHERE dots IS NOT NULL) AS innings_dots_known,
        COUNT(*) FILTER (WHERE wickets >= 4) AS four_wickets,
        COUNT(*) FILTER (WHERE wickets >= 5) AS five_wickets,
        (array_agg(wickets || '/' || runs_conceded ORDER BY wickets DESC, runs_conceded ASC)
            FILTER (WHERE wickets IS NOT NULL AND runs_conceded IS NOT NULL))[1] AS best_bowling,
        COUNT(*) FILTER (WHERE provenance = 'scorecard') AS scorecard_innings,
        COUNT(DISTINCT cid) FILTER (WHERE coverage_status <> '{cov.FULL}') AS partial_matches,
        MIN(start_date) AS first_date, MAX(start_date) AS last_date,
        array_agg(DISTINCT team_name) AS teams
    FROM bowl GROUP BY 1, 2
)"""


def _fielding_sql(grp: Optional[str]) -> str:
    g = grp or "NULL::text"
    return f"""
agg AS (
    SELECT player_id, {g} AS grp, SUM(catches) AS catches, SUM(stumpings) AS stumpings, SUM(run_outs) AS run_outs,
           SUM(catches + stumpings + run_outs) AS dismissals, 0 AS scorecard_innings,
           COUNT(DISTINCT cid) FILTER (WHERE coverage_status <> '{cov.FULL}') AS partial_matches,
           MIN(start_date) AS first_date, MAX(start_date) AS last_date, array_agg(DISTINCT team_name) AS teams
    FROM fld GROUP BY 1, 2
)"""


# ============================================================================ player profile scope (cached)

def _profile_scope(db: Session, formats: List[str], gender: str) -> dict:
    """Per-player workload, career span and keeping evidence for role / status / debut filters."""
    key = (tuple(sorted(formats)), gender)
    with _lock:
        if key in _profiles:
            return _profiles[key]
    params = {"f": list(formats), "g": gender}
    rows = db.execute(text("""
        WITH b AS (SELECT player_id, SUM(balls) AS balls, COUNT(*) AS inns, MIN(start_date) AS f, MAX(start_date) AS l
                   FROM scouting_bat_innings WHERE match_format = ANY(:f) AND gender = :g GROUP BY 1),
             w AS (SELECT player_id, SUM(legal_balls) AS balls, COUNT(*) AS inns, MIN(start_date) AS f, MAX(start_date) AS l
                   FROM scouting_bowl_innings WHERE match_format = ANY(:f) AND gender = :g GROUP BY 1)
        SELECT COALESCE(b.player_id, w.player_id) AS player_id, b.balls AS bat_balls, b.inns AS bat_inns,
               w.balls AS bowl_balls, w.inns AS bowl_inns, LEAST(b.f, w.f) AS first_date, GREATEST(b.l, w.l) AS last_date
        FROM b FULL OUTER JOIN w ON w.player_id = b.player_id"""), params).mappings().all()
    keepers = {pid for (pid,) in db.execute(text("""
        SELECT DISTINCT f.player_id FROM scouting_field_innings f JOIN matches m ON m.id = f.match_id
        WHERE f.stumpings > 0 AND m.match_format = ANY(:f) AND lower(m.gender) = :g"""), params)}
    directory = player_search.get_directory(db)
    out = {}
    for r in rows:
        entry = directory.players.get(r["player_id"])
        role = classify_player_role(r["bat_balls"], r["bat_inns"], r["bowl_balls"], r["bowl_inns"],
                                    entry.primary_role if entry else None)[0]
        out[r["player_id"]] = {"role": role, "keeper": r["player_id"] in keepers,
                               "first": r["first_date"], "last": r["last_date"]}
    latest = directory.latest_by_gender.get(gender)
    result = {"players": out, "latest": latest}
    with _lock:
        _profiles[key] = result
    return result


def _role_matches(role: str, keeper: bool, wanted: Iterable[str]) -> bool:
    for w in wanted:
        if w == "wicketkeeper" and (keeper or role == "Wicketkeeper-Batter"):
            return True
        if w in player_search.ROLE_FILTERS and role in player_search.ROLE_FILTERS[w]:
            return True
    return False


def _allowed_players(db: Session, q: RecordQuery) -> Tuple[Optional[List[str]], List[str]]:
    """Player ids passing player-attribute filters, or None when no such filter is set. Also notes."""
    f = q.filters
    notes: List[str] = []
    if f.age_from is not None or f.age_to is not None:
        notes.append("Age uses dates of birth from Wikidata and official profiles. Players with no recorded "
                     "date of birth are left out; this mostly affects associate and women's T20I players.")
    if not (f.roles or f.bowling_types or f.batting_hands or f.status or f.debut_from or f.debut_to):
        return None, notes
    directory = player_search.get_directory(db)
    scope = _profile_scope(db, list(f.formats), f.gender)
    allowed, unknown_type, unknown_hand = [], 0, 0
    for pid, prof in scope["players"].items():
        entry = directory.players.get(pid)
        if f.roles and not _role_matches(prof["role"], prof["keeper"], f.roles):
            continue
        if f.bowling_types:
            btype = (entry.bowling_type or "").lower() if entry else ""
            if btype not in ("pace", "spin"):
                if prof["role"] in ("Specialist Bowler", "Bowling All-Rounder", "Batting All-Rounder"):
                    unknown_type += 1
                continue
            if btype not in f.bowling_types:
                continue
        if f.batting_hands:
            hand = (entry.batting_style or "").lower() if entry else ""
            if not hand:
                unknown_hand += 1
                continue
            if not any(h.lower().split()[0] in hand for h in f.batting_hands):
                continue
        if f.status:
            latest = scope["latest"]
            if not (latest and prof["last"]):
                continue
            active = prof["last"] >= latest - timedelta(days=player_search.ACTIVE_WINDOW_DAYS)
            if (f.status == "active") != active:
                continue
        if f.debut_from and (not prof["first"] or prof["first"].year < f.debut_from):
            continue
        if f.debut_to and (not prof["first"] or prof["first"].year > f.debut_to):
            continue
        allowed.append(pid)
    if unknown_type:
        notes.append(f"{unknown_type} bowlers in these formats have no recorded bowling type (pace/spin) and were "
                     "excluded by the bowling-type filter. Bowling type is only known for players in the "
                     "style reference data.")
    if unknown_hand:
        notes.append(f"Batting hand is not recorded for {unknown_hand} players; they were excluded by the batting-hand filter.")
    return allowed, notes


# ============================================================================ coverage

def _coverage_start(db: Session, format_class: str, gender: str) -> Optional[date]:
    key = (format_class, gender)
    with _lock:
        if key in _coverage_starts:
            return _coverage_starts[key]
    value = db.execute(text("SELECT MIN(start_date) FROM canonical_matches WHERE format_class = :f AND gender = :g"),
                       {"f": format_class, "g": gender}).scalar()
    with _lock:
        _coverage_starts[key] = value
    return value


def _scope_coverage(db: Session, q: RecordQuery, p: _Params) -> dict:
    sql = f"WITH {_base_ctes(q, p)} SELECT cm.coverage_status, COUNT(*) AS n, MIN(cm.start_date) AS first, MAX(cm.start_date) AS last FROM cm GROUP BY 1"
    rows = _execute(db, sql, p)
    by_status = {r["coverage_status"]: r["n"] for r in rows}
    total = sum(by_status.values())
    first = min((r["first"] for r in rows), default=None)
    last = max((r["last"] for r in rows), default=None)
    return {"matches": total, "by_status": by_status, "first_date": first, "last_date": last,
            "full_ball_by_ball": by_status.get(cov.FULL, 0)}


def _scope_notes(db: Session, q: RecordQuery, scope_cov: dict, discipline: Optional[str] = None) -> List[dict]:
    f = q.filters
    notes = []
    if f.batting_conditions() and discipline and discipline != BATTING:
        notes.append({"level": "warning", "code": "batting_conditions_ignored",
                      "text": "Batting position, runs-in-innings and dismissal filters describe a batting innings, so they "
                              "were not applied to these " + discipline + " figures."})
    if f.career_match:
        notes.append({"level": "info", "code": "career_match_basis",
                      "text": "Debut and last match mean the first and last match in the selected formats that the data "
                              "holds. Debuts are only counted once the source is reasonably complete (from a year after the data "
                              "starts, and from 2006 for men's Tests / 2003 for men's ODIs), because earlier first "
                              "appearances are often not real debuts."})
    if f.toss or f.bat_first:
        notes.append({"level": "info", "code": "toss_basis",
                      "text": "Toss and batting-first are worked out from the recorded toss winner and decision, relative "
                              "to the player's side."})
    for fmt in f.formats:
        for fc in FORMAT_CLASSES[fmt]:
            start = _coverage_start(db, fc, f.gender)
            if start is None:
                continue
            if not f.date_from or f.date_from < start:
                notes.append({"level": "warning", "code": "coverage_start",
                              "text": f"{catalog.FORMAT_LABELS[fmt]} data starts on {start.isoformat()}. Matches before "
                                      "then are not in any integrated source, so career records that began earlier "
                                      "are incomplete."})
            dense = DENSE_FROM.get((fc, f.gender))
            if dense and (not f.date_from or f.date_from < dense) and (not f.date_to or f.date_to >= start):
                notes.append({"level": "warning", "code": "sparse_era",
                              "text": f"The source holds only part of the {fmt} matches played before {dense.year}; "
                                      f"totals that include {start.year}–{dense.year - 1} are under-counted."})
    partial = scope_cov["matches"] - scope_cov["full_ball_by_ball"]
    if partial:
        notes.append({"level": "info", "code": "partial_coverage",
                      "text": f"{partial} of {scope_cov['matches']} matches in scope are not fully ball-by-ball; "
                              "scorecard values are used where validated and metrics needing missing fields are marked incomplete."})
    if f.venue_relation:
        notes.append({"level": "info", "code": "home_away_basis",
                      "text": "Home / away / neutral is decided by venue country against the side's verified country. "
                              "Matches where either cannot be established (most franchise and domestic cricket) are "
                              "left out of home/away filters."})
    if f.exclude_nationality and any(fmt in catalog.DOMESTIC_FORMATS for fmt in f.formats):
        notes.append({"level": "info", "code": "exclude_nationality_basis",
                      "text": "In domestic and franchise cricket, players without a recorded nationality are kept when "
                              "excluding a country."})
    if f.nationality and any(fmt in catalog.DOMESTIC_FORMATS for fmt in f.formats):
        notes.append({"level": "info", "code": "nationality_basis",
                      "text": "In domestic and franchise cricket nationality comes from the player's recorded "
                              "international affiliation; players without one are not matched."})
    return notes


# ============================================================================ ranking

def _fmt_overs(balls) -> Optional[str]:
    return None if balls is None else f"{balls // 6}.{balls % 6}"


def _metric_values(discipline: str, row: dict) -> Tuple[dict, dict]:
    """Return (values, statuses) for every player-level metric of a discipline from summed components."""
    vals, status = {}, {}

    def put(key, value, known: Optional[int] = None, total: Optional[int] = None):
        vals[key] = value
        if known is None or total is None or total == 0:
            status[key] = "verified"
        elif known == total:
            status[key] = "verified"
        elif known == 0:
            status[key] = "unavailable"
            vals[key] = None
        else:
            status[key] = "incomplete"

    if discipline == BATTING:
        n = row["innings"]
        put("matches", row.get("matches"))
        put("innings", n)
        put("not_outs", row["not_outs"], row["innings_out_known"], n)
        put("runs", row["runs"], row["innings_runs_known"], n)
        put("balls", row["balls"], row["innings_balls_known"], n)
        hs = row.get("hs_runs")
        put("highest_score", None if hs is None else f"{hs}{'*' if row.get('hs_out') is False else ''}",
            row["innings_runs_known"], n)
        for key in ("hundreds", "double_hundreds", "triple_hundreds", "fifties", "fifty_plus"):
            put(key, row[key], row["innings_runs_known"], n)
        put("ducks", row["ducks"], min(row["innings_runs_known"], row["innings_out_known"]), n)
        put("fours", row["fours"], row["innings_bnd_known"], n)
        put("sixes", row["sixes"], row["innings_bnd_known"], n)
        for key, known in (("batting_average", min(row["innings_runs_known"], row["innings_out_known"])),
                           ("strike_rate", row["innings_balls_known"]),
                           ("boundary_pct", row["innings_bnd_known"])):
            put(key, catalog.METRICS[key].value(row), known, n)
        vals["_hs_sort"] = (hs if hs is not None else -1, 1 if row.get("hs_out") is False else 0)
    elif discipline == BOWLING:
        n = row["bowl_innings"]
        put("bowl_matches", row.get("matches"))
        put("bowl_innings", n)
        put("legal_balls", row["legal_balls_total"], row["innings_balls_known"], n)
        put("overs", _fmt_overs(row["legal_balls_total"]), row["innings_balls_known"], n)
        put("maidens", row["maidens"], row["innings_maidens_known"], n)
        put("runs_conceded", row["runs_conceded"], row["innings_runs_known"], n)
        put("wickets", row["wickets"], row["innings_wkts_known"], n)
        put("four_wickets", row["four_wickets"], row["innings_wkts_known"], n)
        put("five_wickets", row["five_wickets"], row["innings_wkts_known"], n)
        put("ten_wickets", row.get("ten_wickets") if row.get("multi_innings_matches") else None)
        put("best_bowling", row["best_bowling"])
        put("best_match", row.get("best_match"))
        for key, known in (("bowling_average", min(row["innings_runs_known"], row["innings_wkts_known"])),
                           ("economy", min(row["innings_runs_known"], row["innings_balls_known"])),
                           ("bowling_strike_rate", min(row["innings_balls_known"], row["innings_wkts_known"])),
                           ("dot_pct", row["innings_dots_known"])):
            put(key, catalog.METRICS[key].value(row), known, n)
        bb = row.get("best_bowling")
        vals["_bb_sort"] = (int(bb.split("/")[0]), -int(bb.split("/")[1])) if bb else (-1, 0)
        bm = row.get("best_match")
        vals["_bm_sort"] = (int(bm.split("/")[0]), -int(bm.split("/")[1])) if bm else (-1, 0)
    else:
        put("field_matches", row.get("matches"))
        for key in ("catches", "stumpings", "run_outs", "dismissals"):
            put(key, row[key])
    return vals, status


def _sort_key(metric_key: str, vals: dict):
    if metric_key == "highest_score":
        return vals.get("_hs_sort")
    if metric_key == "best_bowling":
        return vals.get("_bb_sort")
    if metric_key == "best_match":
        return vals.get("_bm_sort")
    return vals.get(metric_key)


def _qualifies(q: RecordQuery, vals: dict, row: dict, applied: dict) -> bool:
    d = q.metric_def.discipline
    innings = row.get("innings") if d == BATTING else row.get("bowl_innings")
    balls = row.get("balls") if d == BATTING else row.get("legal_balls")
    checks = {
        "min_matches": row.get("matches"), "min_innings": innings, "min_runs": row.get("runs"),
        "min_balls": balls, "min_wickets": row.get("wickets"),
    }
    for key, threshold in applied.items():
        if threshold and (checks.get(key) is None or checks[key] < threshold):
            return False
    ops = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b,
           "<": lambda a, b: a < b, "=": lambda a, b: a == b}
    for c in q.conditions:
        v = vals.get(c.metric)
        if v is None or not ops[c.op](v, c.value):
            return False
    return True


def _applied_qualification(q: RecordQuery) -> dict:
    applied = {k: v for k, v in q.qualification.model_dump().items() if v is not None}
    if q.use_default_qualification and not q.filters.player_ids:
        for k, v in catalog.default_qualification(q.metric_def, list(q.filters.formats)).items():
            applied.setdefault(k, v)
    return applied


def _orient(value, higher_first: bool):
    """Sort key so that ascending order puts the wanted end first; unknown values always sort last."""
    if value is None:
        return (1,)
    if isinstance(value, tuple):
        return (0, *[(-v if higher_first else v) for v in value])
    if isinstance(value, (int, float)):
        return (0, -value if higher_first else value)
    return (0, value)


def _rank(rows: List[dict], key_fn, desc: bool = True) -> None:
    """Standard competition ranking (1, 2, 2, 4); ties share a rank and are marked."""
    prev, rank = object(), 0
    for i, r in enumerate(rows):
        k = key_fn(r)
        if k != prev:
            rank = i + 1
            prev = k
        r["rank"] = rank
    counts = defaultdict(int)
    for r in rows:
        counts[r["rank"]] += 1
    for r in rows:
        r["tied"] = counts[r["rank"]] > 1


def _player_card(directory, profiles: dict, pid: str) -> dict:
    entry = directory.players.get(pid)
    prof = profiles.get(pid) or {}
    return {
        "id": pid,
        "name": entry.name if entry else pid,
        "full_name": entry.full_name if entry and entry.full_name and entry.full_name != entry.name else None,
        "nationality": entry.nationality if entry else None,
        "role": prof.get("role"),
        "bowling_type": entry.bowling_type if entry else None,
        "bowling_style": entry.bowling_style if entry else None,
        "batting_style": entry.batting_style if entry else None,
        "image": entry.player_image if entry else None,
    }


def _row_flags(q: RecordQuery, db: Session, row: dict, first_in_format: Optional[date]) -> List[dict]:
    flags = []
    f = q.filters
    for fmt in f.formats:
        for fc in FORMAT_CLASSES[fmt]:
            start = _coverage_start(db, fc, f.gender)
            if start and first_in_format and first_in_format - start <= PRE_COVERAGE_WINDOW:
                flags.append({"code": "pre_coverage", "text": f"First recorded {fmt} match is {first_in_format.isoformat()}, "
                              f"within a year of the start of {fmt} data ({start.isoformat()}); earlier matches are probably missing."})
                break
            dense = DENSE_FROM.get((fc, f.gender))
            if dense and row.get("first_date") and row["first_date"] < dense:
                flags.append({"code": "sparse_era", "text": f"Includes {fmt} matches before {dense.year}, when the source is incomplete."})
                break
    if row.get("scorecard_innings"):
        flags.append({"code": "scorecard", "text": f"{row['scorecard_innings']} innings from scorecards (no ball-by-ball)."})
    if row.get("partial_matches"):
        flags.append({"code": "partial", "text": f"{row['partial_matches']} matches with partial delivery data."})
    return flags


def _first_dates(db: Session, q: RecordQuery, pids: List[str]) -> Dict[str, date]:
    """First recorded match per player in the queried formats (unfiltered), for pre-coverage flags."""
    if not pids:
        return {}
    scope = _profile_scope(db, list(q.filters.formats), q.filters.gender)
    return {pid: scope["players"].get(pid, {}).get("first") for pid in pids}


# ============================================================================ execution

def _plain(v):
    """SQL sums arrive as Decimal; the engine works in int / float only."""
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def _execute(db: Session, sql: str, params: dict):
    """Run an engine statement. The filtered match set is a computed CTE whose size the planner badly
    under-estimates (country normalisation, side filters), which leads it into nested loops over
    hundreds of thousands of innings. Hash joins are always the right shape here, so nested loops are
    disabled for this statement only (transaction-local, restored straight after)."""
    db.execute(text("SET LOCAL enable_nestloop = off"))
    try:
        return [{k: _plain(v) for k, v in r._mapping.items()} for r in db.execute(text(sql), params)]
    finally:
        db.execute(text("SET LOCAL enable_nestloop = on"))


def _cache_key(q: RecordQuery) -> str:
    return hashlib.sha1(json.dumps(q.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()


def run(db: Session, q: RecordQuery) -> dict:
    """Execute a structured records query. Deterministic; cached per normalised query."""
    key = _cache_key(q)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return {**_cache[key], "cached": True}
    t0 = time.perf_counter()
    m = q.metric_def
    if m.level == PLAYER:
        result = _run_player_level(db, q)
    else:
        result = _run_record_level(db, q)
    result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
    result["cached"] = False
    with _lock:
        _cache[key] = result
        while len(_cache) > _MAX:
            _cache.popitem(last=False)
    return result


def _facts_for(discipline: str):
    return {BATTING: _bat_facts, BOWLING: _bowl_facts, FIELDING: _field_facts}[discipline]


def _run_player_level(db: Session, q: RecordQuery) -> dict:
    m = q.metric_def
    d = m.discipline
    allowed, player_notes = _allowed_players(db, q)
    p = _Params()
    grp = _group_expr(q)
    fact_ctes = [_facts_for(d)(q, p, allowed)]
    # Matches need the other disciplines' facts (a bowler who never batted still played).
    if not _fact_filtered(q, d):
        fact_ctes.append(_appearance_facts(q, p, allowed))
        for other in (BATTING, BOWLING):
            if other != d:
                # Batting-innings conditions describe the ranked batting only, never the match count.
                fact_ctes.append(_bat_facts(q, p, allowed, conditions=False) if other == BATTING
                                 else _facts_for(other)(q, p, allowed))
    agg = {BATTING: _batting_sql, BOWLING: _bowling_sql, FIELDING: _fielding_sql}[d](grp)
    join_bm = "LEFT JOIN bm_agg ON bm_agg.player_id = agg.player_id AND bm_agg.grp IS NOT DISTINCT FROM agg.grp" if d == BOWLING else ""
    bm_cols = ", bm_agg.ten_wickets, bm_agg.best_match, bm_agg.multi_innings_matches" if d == BOWLING else ""
    sql = (f"WITH {_base_ctes(q, p, db)},\n" + ",\n".join(fact_ctes) + f",\n{_matches_cte(q, d, grp)},\n{agg}\n"
           f"SELECT agg.*, mt.matches{bm_cols} FROM agg LEFT JOIN mt ON mt.player_id = agg.player_id "
           f"AND mt.grp IS NOT DISTINCT FROM agg.grp {join_bm}")
    raw = _execute(db, sql, p)

    scope_p = _Params()
    scope_cov = _scope_coverage(db, q, scope_p)
    notes = _scope_notes(db, q, scope_cov, d) + [{"level": "info", "code": "player_filter", "text": t} for t in player_notes]
    if d == BOWLING and any(r.get("innings_maidens_known", 0) < r.get("bowl_innings", 0) for r in raw):
        notes.append({"level": "warning", "code": "maidens_missing",
                      "text": "Maidens are not yet computed for some innings (run scripts/build_records_support.py); "
                              "maiden totals are marked incomplete, never zero."})
    if d == FIELDING:
        notes.append({"level": "info", "code": "fielding_basis",
                      "text": "Fielding comes from ball-by-ball data only. Caught-and-bowled counts as a catch for the "
                              "bowler. Some run outs have no fielder recorded in the source and cannot be credited."})

    applied = _applied_qualification(q)
    directory = player_search.get_directory(db)
    profiles = _profile_scope(db, list(q.filters.formats), q.filters.gender)["players"]
    first_dates = _first_dates(db, q, list({r["player_id"] for r in raw}))
    desc = q.effective_dir() == "desc"

    def build(r):
        vals, status = _metric_values(d, r)
        return {"player_id": r["player_id"], "group": r["grp"], "raw": r, "values": vals, "status": status}

    built = [build(r) for r in raw]
    rankable = [b for b in built if _sort_key(q.metric, b["values"]) is not None]
    qualified = [b for b in rankable if _qualifies(q, b["values"], b["raw"], applied)]
    excluded_by_qualification = len(rankable) - len(qualified)
    if m.kind == "count" and desc:
        # "Most hundreds" lists players who made at least one; zero rows are noise, not records.
        qualified = [b for b in qualified if (_sort_key(q.metric, b["values"]) or 0) > 0]

    def sort_key(b):
        vals = b["values"]
        key = [_orient(_sort_key(q.metric, vals), desc)]
        for t in m.tiebreak:
            key.append(_orient(vals.get(t), catalog.METRICS[t].higher_is_better))
        return key

    columns = q.columns or catalog.DEFAULT_COLUMNS[d]
    if q.metric not in columns:
        columns = [q.metric] + list(columns)

    def present(b):
        r = b["raw"]
        return {
            "rank": b.get("rank"), "tied": b.get("tied", False), "group": b["group"],
            "player": _player_card(directory, profiles, b["player_id"]),
            "teams": sorted(t for t in (r.get("teams") or []) if t),
            "metric_value": b["values"].get(q.metric),
            "values": {k: v for k, v in b["values"].items() if not k.startswith("_")},
            "status": dict(b["status"]),
            "first_date": r.get("first_date"), "last_date": r.get("last_date"),
            "provenance": {"scorecard_innings": r.get("scorecard_innings", 0),
                           "partial_matches": r.get("partial_matches", 0)},
            "flags": _row_flags(q, db, r, first_dates.get(b["player_id"])),
        }

    def order(rows):
        ordered = sorted(rows, key=sort_key)
        _rank(ordered, lambda b: _sort_key(q.metric, b["values"]), desc)
        return ordered

    response = {
        "kind": "player", "metric": _metric_meta(m), "discipline": d, "sort_dir": q.effective_dir(),
        "columns": [_metric_meta(catalog.METRICS[c]) for c in columns],
        "qualification": applied, "excluded_by_qualification": max(0, excluded_by_qualification),
        "coverage": scope_cov, "notes": notes, "query": q.model_dump(mode="json"),
    }
    if q.aggregation == "combined":
        ordered = order(qualified)
        response["total"] = len(ordered)
        response["rows"] = [present(b) for b in ordered[q.offset:q.offset + q.limit]]
        response["chart"] = _chart(response["rows"], q.metric)
    elif q.aggregation == "split":
        groups = defaultdict(list)
        for b in qualified:
            groups[b["group"]].append(b)
        out = []
        for g in sorted(groups, key=lambda g: (-len(groups[g]), str(g))):
            ordered = order(groups[g])
            out.append({"group": g, "total": len(ordered),
                        "rows": [present(b) for b in ordered[:q.limit]]})
        response["groups"] = out
        response["total"] = sum(len(g["rows"]) for g in out)
    else:  # comparison: per-player values across groups, players chosen by the combined ranking
        response.update(_comparison(db, q, built, applied, present, order))
    return response


def _comparison(db, q: RecordQuery, built, applied, present, order) -> dict:
    """Rank on the combined figure, then show each top player's value in every group."""
    combined_q = q.model_copy(update={"aggregation": "combined", "limit": max(q.limit, 10), "offset": 0})
    combined = _run_player_level(db, combined_q)
    top_ids = [r["player"]["id"] for r in combined["rows"][:min(q.limit, 25)]]
    by_player = defaultdict(dict)
    for b in built:
        if b["player_id"] in top_ids:
            by_player[b["player_id"]][b["group"]] = {
                "value": b["values"].get(q.metric), "status": b["status"].get(q.metric),
                "values": {k: v for k, v in b["values"].items() if not k.startswith("_")},
            }
    groups = sorted({g for pdata in by_player.values() for g in pdata}, key=lambda g: str(g))
    rows = []
    for r in combined["rows"][:len(top_ids)]:
        rows.append({**r, "by_group": by_player.get(r["player"]["id"], {})})
    return {"rows": rows, "groups_list": groups, "total": combined["total"],
            "excluded_by_qualification": combined["excluded_by_qualification"]}


def _chart(rows: List[dict], metric_key: str) -> List[dict]:
    return [{"label": r["player"]["name"], "value": r["metric_value"], "id": r["player"]["id"]}
            for r in rows[:15] if isinstance(r["metric_value"], (int, float))]


def _metric_meta(m: catalog.Metric) -> dict:
    return {"key": m.key, "label": m.label, "short": m.short, "discipline": m.discipline, "level": m.level,
            "higher_is_better": m.higher_is_better, "kind": m.kind, "format": m.fmt, "description": m.description}


def _run_record_level(db: Session, q: RecordQuery) -> dict:
    """Single-innings and single-match records (highest scores, best figures)."""
    m = q.metric_def
    allowed, player_notes = _allowed_players(db, q)
    p = _Params()
    limit, offset = p.add(q.limit), p.add(q.offset)
    by_date = q.order_by == "date"
    # Chronological lists ("innings by innings"): sort_dir picks oldest or newest first.
    date_dir = "DESC" if q.effective_dir() == "desc" else "ASC"
    if m.key == "innings_score":
        facts = _bat_facts(q, p, allowed)
        body = f"""
SELECT player_id, cid, match_id, innings_number, start_date, format_class, venue_name, venue_country_raw, relation,
       team_name, opp_name, tournament, provenance, coverage_status, runs, balls, fours, sixes, is_out,
       COUNT(*) OVER () AS total
FROM bat WHERE runs IS NOT NULL
ORDER BY {f"start_date {date_dir}, cid, innings_number" if by_date else "runs DESC, (is_out IS FALSE) DESC, balls ASC NULLS LAST, start_date ASC"}
LIMIT {limit} OFFSET {offset}"""
    elif m.key == "innings_figures":
        facts = _bowl_facts(q, p, allowed)
        body = f"""
SELECT player_id, cid, match_id, innings_number, start_date, format_class, venue_name, venue_country_raw, relation,
       team_name, opp_name, tournament, provenance, coverage_status, wickets, runs_conceded, legal_balls, maidens,
       COUNT(*) OVER () AS total
FROM bowl WHERE wickets IS NOT NULL AND runs_conceded IS NOT NULL AND wickets > 0
ORDER BY {f"start_date {date_dir}, cid, innings_number" if by_date else "wickets DESC, runs_conceded ASC, legal_balls ASC NULLS LAST, start_date ASC"}
LIMIT {limit} OFFSET {offset}"""
    elif m.key == "match_runs":
        facts = _bat_facts(q, p, allowed)
        body = f"""
SELECT player_id, cid, MIN(match_id) AS match_id, MIN(start_date) AS start_date, MIN(format_class) AS format_class,
       MIN(venue_name) AS venue_name, MIN(venue_country_raw) AS venue_country_raw, MIN(relation) AS relation,
       MIN(team_name) AS team_name, MIN(opp_name) AS opp_name, MIN(tournament) AS tournament,
       CASE WHEN bool_or(provenance = 'scorecard') THEN 'scorecard' ELSE 'ball_by_ball' END AS provenance,
       MIN(coverage_status) AS coverage_status,
       SUM(runs) AS runs, SUM(balls) AS balls, SUM(fours) AS fours, SUM(sixes) AS sixes,
       COUNT(*) AS innings_batted, COUNT(*) FILTER (WHERE is_out) AS outs,
       string_agg(runs::text || CASE WHEN is_out IS FALSE THEN '*' ELSE '' END, ' & ' ORDER BY innings_number) AS scores,
       COUNT(*) OVER () AS total
FROM bat GROUP BY player_id, cid
HAVING bool_and(runs IS NOT NULL)
ORDER BY {f"MIN(start_date) {date_dir}, cid" if by_date else "SUM(runs) DESC, MIN(start_date) ASC"}
LIMIT {limit} OFFSET {offset}"""
    else:  # match_figures
        facts = _bowl_facts(q, p, allowed)
        body = f"""
SELECT player_id, cid, MIN(match_id) AS match_id, MIN(start_date) AS start_date, MIN(format_class) AS format_class,
       MIN(venue_name) AS venue_name, MIN(venue_country_raw) AS venue_country_raw, MIN(relation) AS relation,
       MIN(team_name) AS team_name, MIN(opp_name) AS opp_name, MIN(tournament) AS tournament,
       CASE WHEN bool_or(provenance = 'scorecard') THEN 'scorecard' ELSE 'ball_by_ball' END AS provenance,
       MIN(coverage_status) AS coverage_status,
       SUM(wickets) AS wickets, SUM(runs_conceded) AS runs_conceded, SUM(legal_balls) AS legal_balls,
       COUNT(*) AS innings_bowled, COUNT(*) OVER () AS total
FROM bowl GROUP BY player_id, cid
HAVING bool_and(wickets IS NOT NULL AND runs_conceded IS NOT NULL) AND SUM(wickets) > 0
ORDER BY {f"MIN(start_date) {date_dir}, cid" if by_date else "SUM(wickets) DESC, SUM(runs_conceded) ASC, MIN(start_date) ASC"}
LIMIT {limit} OFFSET {offset}"""
    sql = f"WITH {_base_ctes(q, p, db)},\n{facts}\n{body}"
    rows = _execute(db, sql, p)
    directory = player_search.get_directory(db)
    profiles = _profile_scope(db, list(q.filters.formats), q.filters.gender)["players"]
    scope_cov = _scope_coverage(db, q, _Params())
    notes = _scope_notes(db, q, scope_cov, m.discipline) + [{"level": "info", "code": "player_filter", "text": t} for t in player_notes]
    total = rows[0]["total"] if rows else 0
    out = []
    for i, r in enumerate(rows):
        if m.key == "innings_score":
            value = f"{r['runs']}{'*' if r['is_out'] is False else ''}"
            sort_key = (r["runs"], r["is_out"] is False)
            extra = {"runs": r["runs"], "balls": r["balls"], "fours": r["fours"], "sixes": r["sixes"],
                     "not_out": r["is_out"] is False,
                     "strike_rate": round(100 * r["runs"] / r["balls"], 2) if r["balls"] else None}
        elif m.key == "match_runs":
            value = str(r["runs"])
            sort_key = (r["runs"],)
            extra = {"runs": r["runs"], "scores": r["scores"], "innings": r["innings_batted"], "balls": r["balls"],
                     "fours": r["fours"], "sixes": r["sixes"]}
        else:
            value = f"{r['wickets']}/{r['runs_conceded']}"
            sort_key = (r["wickets"], -r["runs_conceded"])
            extra = {"wickets": r["wickets"], "runs_conceded": r["runs_conceded"], "overs": _fmt_overs(r["legal_balls"]),
                     "economy": round(6 * r["runs_conceded"] / r["legal_balls"], 2) if r.get("legal_balls") else None}
            if m.key == "innings_figures":
                extra["maidens"] = r.get("maidens")
        out.append({
            "_k": sort_key, "player": _player_card(directory, profiles, r["player_id"]), "metric_value": value,
            "values": extra, "match": {
                "canonical_id": r["cid"], "match_id": r["match_id"], "date": r["start_date"],
                "format": _class_label(r["format_class"]), "venue": r["venue_name"],
                "venue_country": geography.display_country(r["venue_country_raw"]), "relation": r["relation"],
                "team": r["team_name"], "opposition": r["opp_name"], "tournament": r["tournament"],
                "innings_number": r.get("innings_number"),
            },
            "provenance": r["provenance"], "coverage_status": r["coverage_status"],
        })
    if by_date:
        for i, x in enumerate(out):
            x["rank"], x["tied"] = i + 1, False
    else:
        _rank(out, lambda x: x["_k"], True)
    for x in out:
        x["rank"] += q.offset
        x.pop("_k")
    return {"kind": m.level, "metric": _metric_meta(m), "discipline": m.discipline,
            "sort_dir": q.effective_dir() if by_date else "desc", "order_by": q.order_by,
            "rows": out, "total": total, "coverage": scope_cov, "notes": notes, "qualification": {},
            "excluded_by_qualification": 0, "columns": [], "query": q.model_dump(mode="json")}


def _class_label(fc: Optional[str]) -> Optional[str]:
    return {"TEST": "Test", "ODI": "ODI", "T20I": "T20I", "T20_DOMESTIC": "T20", "ONE_DAY": "ODM", "LIST_A": "ODM",
            "MULTI_DAY": "MDM", "FIRST_CLASS": "MDM"}.get(fc or "", fc)


# ============================================================================ player scope

def player_scope(db: Session, filters: Filters, player_id: str) -> dict:
    """The matches and innings of one player that satisfy ``filters``, for other analytics to restrict to.

    Returns ``match_ids`` (``matches.id`` of every match he played that passes the match and side
    conditions), and ``bat_innings`` / ``bowl_innings`` (``"<match_id>:<innings_number>"``) when the
    filters select individual innings (innings numbers, or batting position / runs / dismissal), else None.
    The delivery-level profile analytics then count only those matches and innings, so they agree with
    the records engine on what "batting first in a won toss" means.
    """
    f = filters.model_copy(update={"player_ids": [player_id]})
    q = RecordQuery(metric="innings", filters=f, use_default_qualification=False)
    allowed, _ = _allowed_players(db, q)
    p = _Params()
    innings_level = bool(f.innings_numbers)
    bat_level = innings_level or bool(f.batting_conditions())
    played = "SELECT cid FROM bat_all UNION SELECT cid FROM bowl" + ("" if innings_level else " UNION SELECT cid FROM app")
    sql = (f"WITH {_base_ctes(q, p, db)},\n{_bat_facts(q, p, allowed)},\n{_bowl_facts(q, p, allowed)},\n"
           f"{_appearance_facts(q, p, allowed)}\n"
           f"SELECT 'm' AS k, cm.match_id AS mid, NULL::int AS inn FROM ({played}) x JOIN cm ON cm.cid = x.cid "
           f"UNION ALL SELECT 'b', match_id, innings_number FROM bat "
           f"UNION ALL SELECT 'w', match_id, innings_number FROM bowl")
    rows = db.execute(text(sql), dict(p)).all()
    mids = sorted({r.mid for r in rows if r.k == "m" and r.mid})
    bat = sorted({f"{r.mid}:{r.inn}" for r in rows if r.k == "b" and r.mid}) if bat_level else None
    bowl = sorted({f"{r.mid}:{r.inn}" for r in rows if r.k == "w" and r.mid}) if innings_level else None
    if bat_level:   # a match counts for batting only through a matching innings
        mids = sorted(set(mids) | {x.split(":")[0] for x in bat or []})
    return {"match_ids": mids, "bat_innings": bat, "bowl_innings": bowl}
