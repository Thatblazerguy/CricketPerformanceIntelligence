"""Natural-language interpretation (no database: player and competition lookups are skipped)."""
from datetime import date

import pytest

from app.records.interpreter import interpret


def parse(q):
    r = interpret(None, q, today=date(2026, 11, 20))
    assert r["ok"], r
    return r["query"], r


def test_sena_hundreds_by_indians():
    q, r = parse("Most hundreds by Indians in SENA Tests")
    f = q["filters"]
    assert q["metric"] == "hundreds"
    assert f["formats"] == ["Test"]
    assert f["nationality"] == ["India"]
    assert f["venue_groups"] == ["SENA"]
    assert q["sort_dir"] is None            # metric default: most first
    assert {c["field"] for c in r["chips"]} >= {"metric", "formats", "nationality", "venue_groups"}


def test_venue_versus_nationality_versus_opposition():
    q, _ = parse("Most ODI runs by Indians in Australia against England")
    f = q["filters"]
    assert f["nationality"] == ["India"]
    assert f["venue_countries"] == ["Australia"]
    assert f["opposition"] == ["England"]


def test_south_africa_is_not_the_africa_group():
    q, _ = parse("Most five-wicket hauls in South Africa")
    assert q["filters"]["venue_countries"] == ["South Africa"]
    assert q["filters"]["venue_groups"] == []
    assert q["metric"] == "five_wickets"


def test_country_lists_with_commas_and():
    q, _ = parse("Test runs in Australia, England and South Africa")
    assert q["filters"]["venue_countries"] == ["Australia", "England", "South Africa"]


def test_bowling_context_switches_average():
    assert parse("Best Test bowling average in England")[0]["metric"] == "bowling_average"
    assert parse("Best average by spinners in India")[0]["metric"] == "bowling_average"
    assert parse("Highest Test batting average in England")[0]["metric"] == "batting_average"


@pytest.mark.parametrize("text,innings", [
    ("Most fourth-innings hundreds in Test cricket", [4]),
    ("Most runs in the 4th innings of Tests", [4]),
    ("Most first innings fifties in Tests", [1]),
])
def test_innings_numbers(text, innings):
    assert parse(text)[0]["filters"]["innings_numbers"] == innings


def test_year_ranges():
    f = parse("Most wickets in overseas Tests between 2010 and 2025")[0]["filters"]
    assert (f["date_from"], f["date_to"]) == ("2010-01-01", "2025-12-31")
    assert f["venue_relation"] == ["away", "neutral"]
    f = parse("Most ODI runs since 2019")[0]["filters"]
    assert f["date_from"] == "2019-01-01" and f["date_to"] is None
    f = parse("Most Test wickets in the 2000s")[0]["filters"]
    assert (f["date_from"], f["date_to"]) == ("2000-01-01", "2009-12-31")
    f = parse("Most T20I runs 2018-2022")[0]["filters"]
    assert (f["date_from"], f["date_to"]) == ("2018-01-01", "2022-12-31")


def test_pace_bowlers_and_home_away():
    q, _ = parse("Most wickets by Indian fast bowlers in SENA")
    assert q["filters"]["bowling_types"] == ["pace"]
    q, _ = parse("Best batting averages against Australia in away Tests")
    assert q["filters"]["venue_relation"] == ["away"] and q["filters"]["opposition"] == ["Australia"]


def test_t20i_strike_rate_and_lowest():
    q, _ = parse("Highest strike rates in T20Is in India")
    assert q["metric"] == "strike_rate" and q["filters"]["formats"] == ["T20I"]
    q, _ = parse("Lowest Test batting average in England")
    assert q["sort_dir"] == "asc"
    q, _ = parse("Best ODI economy rates")
    assert q["metric"] == "economy" and q["sort_dir"] is None     # economy default is lowest first


def test_single_innings_records():
    assert parse("Highest individual scores by Indian players in Australia")[0]["metric"] == "innings_score"
    assert parse("Best bowling figures in Tests")[0]["metric"] == "innings_figures"
    assert parse("Best match figures in Tests")[0]["metric"] == "match_figures"


def test_qualification_and_conditions():
    q, _ = parse("Test batting average above 50 in England minimum 15 innings")
    assert q["metric"] == "batting_average"
    assert q["qualification"]["min_innings"] == 15
    assert q["conditions"] == [{"metric": "batting_average", "op": ">", "value": 50.0}]


def test_women_and_default_format_warning():
    q, r = parse("Most hundreds by women in Australia")
    assert q["filters"]["gender"] == "female"
    assert any("No format named" in w for w in r["warnings"])


def test_uninterpretable_query_explains():
    r = interpret(None, "asdf qwerty")
    assert r["ok"] is False
    assert "statistic" in r["error"]
    assert r["ignored"] == ["asdf", "qwerty"]
    assert interpret(None, "   ")["ok"] is False


def test_bare_country_is_read_as_side_with_warning():
    q, r = parse("India Test hundreds in England")
    assert q["filters"]["nationality"] == ["India"]
    assert q["filters"]["venue_countries"] == ["England"]
    assert any("read as the players' side" in w for w in r["warnings"])


# ------------------------------------------------------------------ Statsguru-style conditions

@pytest.mark.parametrize("text,field,value", [
    ("Most ODI runs batting first", "bat_first", "batting_first"),
    ("Most ODI runs chasing", "bat_first", "fielding_first"),
    ("Most T20I wickets after winning the toss", "toss", "won"),
    ("Most Test runs after losing the toss", "toss", "lost"),
    ("Highest Test scores on debut", "career_match", ["debut"]),
    ("Most runs in bilateral ODIs", "tournament_sizes", ["two"]),
])
def test_match_conditions(text, field, value):
    assert parse(text)[0]["filters"][field] == value


@pytest.mark.parametrize("text,lo,hi", [
    ("Most Test runs as an opener", 1, 2),
    ("Most Test runs at number 3", 3, 3),
    ("Most ODI runs batting at no five", 5, 5),
    ("Most Test runs in the middle order", 4, 7),
])
def test_batting_positions(text, lo, hi):
    f = parse(text)[0]["filters"]
    assert (f["batting_position_from"], f["batting_position_to"]) == (lo, hi)


def test_dismissal_question_counts_innings():
    q, _ = parse("Most times dismissed lbw in Tests")
    assert q["metric"] == "innings" and q["filters"]["dismissal_types"] == ["lbw"]


def test_views_and_bare_years():
    q, _ = parse("Most ODI runs year by year")
    assert (q["aggregation"], q["split_by"]) == ("split", "year")
    q, _ = parse("Most Test wickets by ground")
    assert q["split_by"] == "ground"
    q, _ = parse("Best Test bowling innings by innings")
    assert q["metric"] == "innings_figures"
    f = parse("Most wickets in IPL 2023")[0]["filters"]
    assert (f["date_from"], f["date_to"]) == ("2023-01-01", "2023-12-31")
    f = parse("Highest Test average minimum 2000 runs")[0]["filters"]
    assert f["date_from"] is None                     # "2000 runs" is a qualification, not a year


def test_metric_phrase_across_a_format_word():
    assert parse("Highest Test score on Test debut")[0]["metric"] == "innings_score"
    assert parse("Best bowling strike rate in ODIs")[0]["metric"] == "bowling_strike_rate"


@pytest.mark.parametrize("text", [
    "best spinner in India for an non indian",
    "Most Test wickets by non-Indian spinners in India",
    "Most wickets by foreign spinners in India",
    "best overseas spinner to play in India",
])
def test_non_nationals_in_a_country(text):
    q, r = parse(text)
    f = q["filters"]
    assert q["metric"] == "wickets" and f["bowling_types"] == ["spin"]
    assert f["exclude_nationality"] == ["India"] and f["nationality"] == [] and f["venue_countries"] == ["India"]
    assert f["venue_relation"] == [] and not r["ignored"]


def test_best_player_type_implies_statistic():
    assert parse("greatest Test opener")[0]["metric"] == "runs"
    assert parse("top fast bowlers in SENA")[0]["metric"] == "wickets"
    assert parse("best finisher in the IPL")[0]["metric"] == "strike_rate"
