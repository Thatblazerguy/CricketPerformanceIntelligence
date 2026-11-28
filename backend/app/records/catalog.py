"""Metric catalogue for the records engine: one definition per statistic.

Every metric states its discipline, the level it ranks at (player aggregate,
single innings, single match), its direction and how it is computed from the
summed innings components returned by ``engine``. Rate metrics name the
denominator they need, and are ``None`` (never 0) when it is zero or unknown.

Cricket rules (consistent with ``app.domain.cricket_rules`` and the per-innings
aggregates in ``app.analytics.scouting_aggregates``):

* Batting average = runs / dismissals (not an average of averages); not-outs,
  retired hurt and retired not out are not dismissals.
* Batting strike rate = 100 x runs / balls faced (wides are not balls faced;
  no-balls are).
* Bowling runs exclude byes, leg-byes and penalty runs; wides and no-balls are
  charged to the bowler. Economy = 6 x runs / legal balls. Bowling average =
  runs / wickets. Bowling strike rate = legal balls / wickets.
* Bowler wickets exclude run outs, retirements, obstructing the field, etc.
* Five-wicket haul: >= 5 wickets in one innings. Ten-wicket match: >= 10
  wickets across the match (multi-innings formats only).
* Hundreds: 100-199; double hundreds 200-299; triple hundreds >= 300 (each
  innings counts once in the highest band it reaches; ``hundreds`` counts every
  innings of 100+, as official records do).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from app.services.player_search import QUALIFIER_BALLS

BATTING, BOWLING, FIELDING = "batting", "bowling", "fielding"
PLAYER, INNINGS, MATCH = "player", "innings", "match"
MULTI_INNINGS_FORMATS = {"Test", "MDM"}
INTERNATIONAL_FORMATS = ("Test", "ODI", "T20I")
DOMESTIC_FORMATS = ("T20", "ODM", "MDM")
ALL_FORMATS = ("Test", "ODI", "T20I", "T20", "ODM", "MDM")
FORMAT_LABELS = {"Test": "Test", "ODI": "ODI", "T20I": "T20I", "T20": "T20 (franchise & domestic)",
                 "ODM": "One-day domestic (List A)", "MDM": "Multi-day domestic (first-class)"}


def _div(n, d, scale=1.0, digits=2) -> Optional[float]:
    if n is None or d in (None, 0):
        return None
    return round(scale * n / d, digits)


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    short: str
    discipline: str
    level: str = PLAYER
    higher_is_better: bool = True
    kind: str = "count"                 # count | rate | figure | score
    fmt: str = "int"                    # int | dec1 | dec2 | pct | text
    compute: Optional[Callable[[dict], object]] = None
    # (component, label) a rate needs before it is ranked; used for default qualification.
    qualifier: Optional[str] = None
    requires: Tuple[str, ...] = ()       # components that must be known for the value to be complete
    description: str = ""
    tiebreak: Tuple[str, ...] = ()

    def value(self, row: dict):
        return self.compute(row) if self.compute else row.get(self.key)


def _bat_avg(r):
    return _div(r.get("runs_known_out"), r.get("outs"))


def _bat_sr(r):
    return _div(r.get("runs_with_balls"), r.get("balls"), 100)


def _bnd_pct(r):
    return _div(r.get("boundary_runs"), r.get("runs_with_bnd"), 100, 1)


def _bowl_avg(r):
    return _div(r.get("runs_conceded_known"), r.get("wickets_known"))


def _econ(r):
    return _div(r.get("runs_with_legal"), r.get("legal_balls"), 6)


def _bowl_sr(r):
    return _div(r.get("legal_with_wkts"), r.get("wickets_with_legal"), 1, 1)


def _dot_pct(r):
    return _div(r.get("dots"), r.get("legal_balls_with_dots"), 100, 1)


METRICS: Dict[str, Metric] = {m.key: m for m in [
    # ---------------------------------------------------------------- batting (player)
    Metric("matches", "Matches", "M", BATTING, description="Matches played in scope (playing XI or any innings)."),
    Metric("innings", "Innings", "Inns", BATTING, description="Innings batted (did-not-bat excluded)."),
    Metric("not_outs", "Not outs", "NO", BATTING),
    Metric("runs", "Runs", "Runs", BATTING, tiebreak=("batting_average",)),
    Metric("balls", "Balls faced", "BF", BATTING, requires=("balls",)),
    Metric("highest_score", "Highest score", "HS", BATTING, kind="score", fmt="text",
           description="Best single innings; * = not out."),
    Metric("batting_average", "Batting average", "Ave", BATTING, kind="rate", fmt="dec2", compute=_bat_avg,
           qualifier="innings", tiebreak=("runs",), description="Runs ÷ dismissals."),
    Metric("strike_rate", "Strike rate", "SR", BATTING, kind="rate", fmt="dec2", compute=_bat_sr,
           qualifier="balls", requires=("balls",), tiebreak=("runs",), description="100 × runs ÷ balls faced."),
    Metric("hundreds", "Hundreds", "100s", BATTING, tiebreak=("runs",), description="Innings of 100 or more."),
    Metric("double_hundreds", "Double hundreds", "200s", BATTING, tiebreak=("hundreds", "runs")),
    Metric("triple_hundreds", "Triple hundreds", "300s", BATTING, tiebreak=("double_hundreds", "runs")),
    Metric("fifties", "Fifties", "50s", BATTING, tiebreak=("hundreds", "runs"), description="Innings of 50–99."),
    Metric("fifty_plus", "50+ scores", "50+", BATTING, tiebreak=("hundreds", "runs")),
    Metric("ducks", "Ducks", "0", BATTING, tiebreak=("innings",), description="Dismissed for 0."),
    Metric("fours", "Fours", "4s", BATTING, requires=("fours",)),
    Metric("sixes", "Sixes", "6s", BATTING, requires=("sixes",)),
    Metric("boundary_pct", "Boundary %", "Bdry%", BATTING, kind="rate", fmt="pct", compute=_bnd_pct,
           qualifier="balls", requires=("fours", "sixes"), description="Share of runs scored in fours and sixes."),
    # ---------------------------------------------------------------- bowling (player)
    Metric("bowl_matches", "Matches", "M", BOWLING),
    Metric("bowl_innings", "Innings bowled", "Inns", BOWLING),
    Metric("legal_balls", "Balls bowled", "Balls", BOWLING, requires=("legal_balls",)),
    Metric("overs", "Overs", "Overs", BOWLING, fmt="text", requires=("legal_balls",)),
    Metric("maidens", "Maidens", "Mdns", BOWLING, requires=("maidens",)),
    Metric("runs_conceded", "Runs conceded", "Runs", BOWLING, higher_is_better=False),
    Metric("wickets", "Wickets", "Wkts", BOWLING, tiebreak=("bowling_average",)),
    Metric("bowling_average", "Bowling average", "Ave", BOWLING, higher_is_better=False, kind="rate", fmt="dec2",
           compute=_bowl_avg, qualifier="legal_balls", tiebreak=("wickets",), description="Runs conceded ÷ wickets."),
    Metric("economy", "Economy rate", "Econ", BOWLING, higher_is_better=False, kind="rate", fmt="dec2",
           compute=_econ, qualifier="legal_balls", requires=("legal_balls",),
           description="Runs conceded per six legal balls."),
    Metric("bowling_strike_rate", "Bowling strike rate", "SR", BOWLING, higher_is_better=False, kind="rate",
           fmt="dec1", compute=_bowl_sr, qualifier="legal_balls", requires=("legal_balls",),
           description="Legal balls per wicket."),
    Metric("four_wickets", "Four-wicket hauls", "4w", BOWLING, tiebreak=("wickets",)),
    Metric("five_wickets", "Five-wicket hauls", "5w", BOWLING, tiebreak=("wickets",),
           description="Five or more wickets in an innings."),
    Metric("ten_wickets", "Ten-wicket matches", "10w", BOWLING, tiebreak=("five_wickets", "wickets"),
           description="Ten or more wickets in a match (multi-innings formats)."),
    Metric("best_bowling", "Best bowling (innings)", "BBI", BOWLING, kind="figure", fmt="text"),
    Metric("best_match", "Best bowling (match)", "BBM", BOWLING, kind="figure", fmt="text"),
    Metric("dot_pct", "Dot-ball %", "Dot%", BOWLING, kind="rate", fmt="pct", compute=_dot_pct,
           qualifier="legal_balls", requires=("dots",), description="Legal balls with no run charged to the bowler."),
    # ---------------------------------------------------------------- fielding (player)
    Metric("field_matches", "Matches", "M", FIELDING),
    Metric("catches", "Catches", "Ct", FIELDING, tiebreak=("dismissals",),
           description="Catches as a fielder, including caught-and-bowled."),
    Metric("stumpings", "Stumpings", "St", FIELDING),
    Metric("run_outs", "Run outs", "RO", FIELDING,
           description="Run outs where the source names this player as a fielder."),
    Metric("dismissals", "Dismissals", "Dis", FIELDING, tiebreak=("catches",),
           description="Catches + stumpings + run outs."),
    # ---------------------------------------------------------------- single innings / match records
    Metric("innings_score", "Highest individual scores", "Runs", BATTING, level=INNINGS, kind="score",
           description="Single innings, ranked by runs (not outs ahead on ties, then fewer balls)."),
    Metric("innings_figures", "Best bowling figures (innings)", "BBI", BOWLING, level=INNINGS, kind="figure",
           description="Single innings, most wickets then fewest runs."),
    Metric("match_figures", "Best bowling figures (match)", "BBM", BOWLING, level=MATCH, kind="figure",
           description="All innings of one match combined, most wickets then fewest runs."),
    Metric("match_runs", "Most runs in a match", "Runs", BATTING, level=MATCH, kind="score",
           description="All innings of one match combined (match totals)."),
]}

# Columns shown by default for each discipline (the ranked metric is always included).
DEFAULT_COLUMNS = {
    BATTING: ["matches", "innings", "not_outs", "runs", "highest_score", "batting_average", "strike_rate",
              "hundreds", "fifties", "ducks"],
    BOWLING: ["bowl_matches", "bowl_innings", "overs", "maidens", "runs_conceded", "wickets", "best_bowling",
              "bowling_average", "economy", "bowling_strike_rate", "five_wickets", "ten_wickets"],
    FIELDING: ["field_matches", "catches", "stumpings", "run_outs", "dismissals"],
}
ALL_COLUMNS = {d: [k for k, m in METRICS.items() if m.discipline == d and m.level == PLAYER]
               for d in (BATTING, BOWLING, FIELDING)}


def metric(key: str) -> Metric:
    try:
        return METRICS[key]
    except KeyError as exc:
        raise ValueError(f"Unknown metric: {key}") from exc


def default_qualification(m: Metric, formats: List[str]) -> Dict[str, int]:
    """Minimum sample before a player is ranked on a rate metric (counting metrics are never thresholded).

    Ball thresholds reuse the Player Search qualifiers so both features rank on the same basis.
    """
    if m.kind != "rate" or m.level != PLAYER:
        return {}
    fmt = formats[0] if len(formats) == 1 else None
    bat_balls, bowl_balls = QUALIFIER_BALLS.get(fmt, QUALIFIER_BALLS[None])
    if m.key == "batting_average":
        return {"min_innings": 10}
    if m.discipline == BATTING:
        return {"min_balls": bat_balls}
    return {"min_balls": bowl_balls}


def catalogue() -> List[dict]:
    return [{"key": m.key, "label": m.label, "short": m.short, "discipline": m.discipline, "level": m.level,
             "higher_is_better": m.higher_is_better, "kind": m.kind, "format": m.fmt,
             "description": m.description} for m in METRICS.values()]
