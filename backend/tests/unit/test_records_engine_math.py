"""Records engine arithmetic, ranking and geography (pure functions, no database)."""
import pytest
from pydantic import ValidationError

from app.records import catalog, engine, geography
from app.records.query import Filters, RecordQuery


def _bat(**kw):
    row = dict(innings=10, innings_runs_known=10, innings_out_known=10, innings_balls_known=10, innings_bnd_known=10,
               runs=500, runs_known_out=500, outs=8, not_outs=2, runs_with_balls=500, balls=1000, fours=40, sixes=5,
               boundary_runs=190, runs_with_bnd=500, hundreds=1, double_hundreds=0, triple_hundreds=0, fifties=3,
               fifty_plus=4, ducks=1, hs_runs=120, hs_out=False, matches=6)
    row.update(kw)
    return row


def test_batting_average_is_runs_over_dismissals():
    vals, status = engine._metric_values(catalog.BATTING, _bat())
    assert vals["batting_average"] == 62.5          # 500 / 8, not an average of averages
    assert vals["strike_rate"] == 50.0               # 100 * 500 / 1000
    assert vals["boundary_pct"] == 38.0              # 190 / 500
    assert vals["highest_score"] == "120*"
    assert status["batting_average"] == "verified"


def test_no_dismissals_gives_no_average_not_zero():
    vals, _ = engine._metric_values(catalog.BATTING, _bat(outs=0, not_outs=10))
    assert vals["batting_average"] is None


def test_unknown_fields_are_incomplete_or_unavailable_never_zero():
    # Two of ten innings come from a scorecard without balls faced.
    vals, status = engine._metric_values(catalog.BATTING, _bat(innings_balls_known=8, balls=800, runs_with_balls=400))
    assert status["strike_rate"] == "incomplete" and vals["strike_rate"] == 50.0
    vals, status = engine._metric_values(catalog.BATTING, _bat(innings_balls_known=0, balls=None, runs_with_balls=None))
    assert status["strike_rate"] == "unavailable" and vals["strike_rate"] is None


def test_bowling_rates_use_correct_denominators():
    row = dict(bowl_innings=4, legal_balls_total=240, innings_balls_known=4, maidens=3, innings_maidens_known=4,
               runs_conceded=120, innings_runs_known=4, wickets=8, innings_wkts_known=4, runs_conceded_known=120,
               wickets_known=8, runs_with_legal=120, legal_balls=240, legal_with_wkts=240, wickets_with_legal=8,
               dots=150, legal_balls_with_dots=240, innings_dots_known=4, four_wickets=1, five_wickets=1,
               best_bowling="5/30", best_match="7/60", ten_wickets=0, multi_innings_matches=2, matches=2)
    vals, _ = engine._metric_values(catalog.BOWLING, row)
    assert vals["bowling_average"] == 15.0          # runs / wickets
    assert vals["economy"] == 3.0                   # 6 * runs / legal balls
    assert vals["bowling_strike_rate"] == 30.0      # legal balls / wickets
    assert vals["dot_pct"] == 62.5
    assert vals["overs"] == "40.0"
    assert vals["_bb_sort"] == (5, -30)


def test_maidens_unknown_are_unavailable():
    row = dict(bowl_innings=2, legal_balls_total=60, innings_balls_known=2, maidens=None, innings_maidens_known=0,
               runs_conceded=40, innings_runs_known=2, wickets=1, innings_wkts_known=2, runs_conceded_known=40,
               wickets_known=1, runs_with_legal=40, legal_balls=60, legal_with_wkts=60, wickets_with_legal=1,
               dots=None, legal_balls_with_dots=None, innings_dots_known=0, four_wickets=0, five_wickets=0,
               best_bowling="1/20", best_match=None, ten_wickets=None, multi_innings_matches=0, matches=1)
    vals, status = engine._metric_values(catalog.BOWLING, row)
    assert vals["maidens"] is None and status["maidens"] == "unavailable"
    assert vals["dot_pct"] is None and status["dot_pct"] == "unavailable"


def test_competition_ranking_shares_ties():
    rows = [{"v": 12}, {"v": 7}, {"v": 7}, {"v": 6}]
    engine._rank(rows, lambda r: r["v"])
    assert [r["rank"] for r in rows] == [1, 2, 2, 4]
    assert [r["tied"] for r in rows] == [False, True, True, False]


def test_orient_puts_unknown_last_in_both_directions():
    values = [3, None, 9]
    assert sorted(values, key=lambda v: engine._orient(v, True)) == [9, 3, None]
    assert sorted(values, key=lambda v: engine._orient(v, False)) == [3, 9, None]


def test_default_qualification_only_for_rates():
    assert catalog.default_qualification(catalog.METRICS["runs"], ["Test"]) == {}
    assert catalog.default_qualification(catalog.METRICS["batting_average"], ["Test"]) == {"min_innings": 10}
    assert catalog.default_qualification(catalog.METRICS["strike_rate"], ["T20I"]) == {"min_balls": 100}
    assert catalog.default_qualification(catalog.METRICS["economy"], ["ODI"]) == {"min_balls": 300}


def test_geography_groups_and_wales():
    assert geography.resolve_countries(groups=["SENA"]) == ["australia", "england", "new zealand", "south africa"]
    assert geography.display_country("Wales") == "England"
    assert geography.resolve_countries(["UAE", "USA"]) == ["united arab emirates", "united states of america"]
    with pytest.raises(ValueError):
        geography.resolve_countries(groups=["NOWHERE"])


def test_query_validation():
    with pytest.raises(ValidationError):
        RecordQuery(metric="not_a_metric")
    with pytest.raises(ValidationError):
        Filters(innings_numbers=[5])
    with pytest.raises(ValidationError):
        Filters(formats=[])
    assert RecordQuery(metric="economy").effective_dir() == "asc"
    assert RecordQuery(metric="runs").effective_dir() == "desc"
