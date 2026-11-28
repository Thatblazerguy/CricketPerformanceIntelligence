"""Records engine against the real CPI database.

Every engine figure is checked against an independent SQL sum over raw
deliveries / wickets (never against the per-innings tables the engine reads),
plus a handful of published records whose matches all fall inside Cricsheet's
coverage. Published figures are used only as test expectations; nothing is
stored or adjusted. Skips when the local dataset is not loaded.
"""
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.analytics.scouting_aggregates import tables_exist
from app.db.session import SessionLocal
from app.main import app
from app.records import engine
from app.records.query import Filters, RecordQuery

KOHLI = "Virat Kohli"
SENA_NORM = ("australia", "england", "wales", "new zealand", "south africa")


@pytest.fixture(scope="module")
def db():
    s = SessionLocal()
    if not tables_exist(s) or not s.execute(text("SELECT 1 FROM scouting_bat_innings LIMIT 1")).scalar():
        pytest.skip("CPI dataset / per-innings aggregates not loaded")
    if s.execute(text("SELECT COUNT(*) FROM scouting_bowl_innings WHERE maidens IS NULL")).scalar():
        pytest.skip("run scripts/build_records_support.py first")
    yield s
    s.close()


@pytest.fixture(autouse=True)
def fresh_cache():
    engine.clear_cache()
    yield


def pid(db, name):
    return db.execute(text("SELECT id FROM players WHERE canonical_name = :n"), {"n": name}).scalar()


def run(db, metric, **filters):
    agg = filters.pop("aggregation", "combined")
    extra = {k: filters.pop(k) for k in ("conditions", "qualification", "use_default_qualification", "limit")
             if k in filters}
    return engine.run(db, RecordQuery(metric=metric, aggregation=agg, filters=Filters(**filters), **extra))


def row_for(result, player_id):
    return next((r for r in result["rows"] if r["player"]["id"] == player_id), None)


# ------------------------------------------------------------------ independent raw computations

RAW_BAT = """
WITH inn AS (
    SELECT mi.id, mi.innings_number, m.start_date FROM match_innings mi JOIN matches m ON m.id = mi.match_id
    JOIN venues v ON v.id = m.venue_id JOIN teams t ON t.id = mi.batting_team_id
    WHERE m.match_format = :fmt AND lower(m.gender) = 'male' AND NOT mi.is_super_over
      AND lower(v.country) = ANY(:countries) AND t.name = :team {extra}
), per AS (
    SELECT d.innings_id, SUM(d.batter_runs) FILTER (WHERE d.batter_id = :p) AS runs,
           COUNT(*) FILTER (WHERE d.batter_id = :p AND d.is_ball_faced_by_batter) AS balls
    FROM deliveries d WHERE d.innings_id IN (SELECT id FROM inn) AND (d.batter_id = :p OR d.non_striker_id = :p)
    GROUP BY 1
), outs AS (
    SELECT DISTINCT d.innings_id FROM wickets w JOIN deliveries d ON d.id = w.delivery_id
    WHERE w.player_out_id = :p AND w.is_batter_dismissed AND d.innings_id IN (SELECT id FROM inn)
)
SELECT COUNT(*) AS innings, COALESCE(SUM(runs), 0) AS runs, SUM(balls) AS balls,
       COUNT(*) FILTER (WHERE runs >= 100) AS hundreds, (SELECT COUNT(*) FROM outs) AS outs
FROM per
"""


def raw_batting(db, player_id, fmt, countries, team, extra=""):
    return db.execute(text(RAW_BAT.format(extra=extra)),
                      {"p": player_id, "fmt": fmt, "countries": list(countries), "team": team}).mappings().one()


# ------------------------------------------------------------------ known records (inside coverage)

def test_kohli_sena_test_hundreds_and_raw_crosscheck(db):
    p = pid(db, KOHLI)
    res = run(db, "hundreds", formats=["Test"], nationality=["India"], venue_groups=["SENA"])
    top = res["rows"][0]
    assert top["player"]["id"] == p and top["rank"] == 1
    assert top["values"]["hundreds"] == 12          # published: 7 Aus + 2 Eng + 2 SA + 1 NZ
    raw = raw_batting(db, p, "Test", SENA_NORM, "India")
    assert top["values"]["runs"] == raw["runs"]
    assert top["values"]["innings"] == raw["innings"]
    assert top["values"]["hundreds"] == raw["hundreds"]
    assert top["values"]["batting_average"] == round(float(raw["runs"]) / raw["outs"], 2)


def test_kohli_career_matches_published_final_test_record(db):
    """Kohli's whole Test career (2011-2025) is inside Cricsheet's coverage."""
    p = pid(db, KOHLI)
    res = run(db, "innings", formats=["Test"], player_ids=[p], use_default_qualification=False)
    v = res["rows"][0]["values"]
    assert (v["matches"], v["innings"], v["runs"], v["hundreds"], v["highest_score"]) == (123, 210, 9230, 30, "254*")
    assert v["batting_average"] == 46.85


def test_indian_test_runs_in_australia(db):
    p = pid(db, KOHLI)
    res = run(db, "runs", formats=["Test"], nationality=["India"], venue_countries=["Australia"])
    r = row_for(res, p)
    assert r["rank"] == 1 and r["values"]["runs"] == 1542 and r["values"]["hundreds"] == 7
    raw = raw_batting(db, p, "Test", ("australia",), "India")
    assert r["values"]["runs"] == raw["runs"] and r["values"]["balls"] == raw["balls"]
    # Tendulkar's Australian Tests before Dec 2001 are not in the source: the row must say so.
    tendulkar = row_for(res, pid(db, "SR Tendulkar"))
    assert any(f["code"] == "pre_coverage" for f in tendulkar["flags"])
    assert any(n["code"] == "coverage_start" for n in res["notes"])


def test_country_wise_sums_to_combined(db):
    p = pid(db, KOHLI)
    base = dict(formats=["Test"], player_ids=[p], venue_countries=["Australia", "England", "South Africa"],
                use_default_qualification=False)
    combined = run(db, "runs", **base)["rows"][0]["values"]
    split = run(db, "runs", aggregation="split", **base)
    groups = {g["group"]: g["rows"][0]["values"] for g in split["groups"]}
    assert set(groups) == {"Australia", "England", "South Africa"}
    for key in ("runs", "innings", "hundreds", "fifties", "ducks", "not_outs", "matches", "balls"):
        assert combined[key] == sum(g[key] for g in groups.values()), key
    assert (groups["England"]["runs"], groups["South Africa"]["runs"]) == (1096, 891)


def test_home_away_neutral_partition_career(db):
    p = pid(db, KOHLI)
    career = run(db, "runs", formats=["Test"], player_ids=[p], use_default_qualification=False)["rows"][0]["values"]
    split = run(db, "runs", formats=["Test"], player_ids=[p], aggregation="split", use_default_qualification=False)
    assert split["query"]["split_by"] == "venue_country"
    rel = engine.run(db, RecordQuery(metric="runs", aggregation="split", split_by="venue_relation",
                                     filters=Filters(formats=["Test"], player_ids=[p]), use_default_qualification=False))
    groups = {g["group"]: g["rows"][0]["values"] for g in rel["groups"]}
    assert set(groups) <= {"home", "away", "neutral"}
    for key in ("runs", "innings", "matches", "hundreds"):
        assert career[key] == sum(g[key] for g in groups.values()), key


def test_fourth_innings_filter(db):
    res = engine.run(db, RecordQuery(metric="innings_score", limit=200,
                                     filters=Filters(formats=["Test"], innings_numbers=[4])))
    assert res["rows"] and all(r["match"]["innings_number"] == 4 for r in res["rows"])
    ranking = run(db, "hundreds", formats=["Test"], innings_numbers=[4], limit=500)
    centuries_in_list = sum(1 for r in res["rows"] if r["values"]["runs"] >= 100)
    assert ranking["rows"][0]["player"]["name"] == "Younis Khan" and ranking["rows"][0]["values"]["hundreds"] == 5
    total_100s = sum(r["values"]["hundreds"] for r in ranking["rows"])
    raw = db.execute(text("""SELECT COUNT(*) FROM scouting_bat_innings WHERE match_format = 'Test' AND gender = 'male'
        AND innings_number = 4 AND runs >= 100""")).scalar()
    assert total_100s == raw and centuries_in_list <= raw


def test_five_wicket_hauls_against_raw_wickets(db):
    res = run(db, "five_wickets", formats=["Test"], venue_countries=["South Africa"])
    top = res["rows"][0]
    raw = db.execute(text("""
        SELECT COUNT(*) FROM (
            SELECT d.innings_id FROM wickets w JOIN deliveries d ON d.id = w.delivery_id
            JOIN match_innings mi ON mi.id = d.innings_id AND NOT mi.is_super_over
            JOIN matches m ON m.id = mi.match_id JOIN venues v ON v.id = m.venue_id
            WHERE d.bowler_id = :p AND w.is_bowler_wicket AND m.match_format = 'Test' AND v.country = 'South Africa'
            GROUP BY 1 HAVING COUNT(*) >= 5) x"""), {"p": top["player"]["id"]}).scalar()
    assert top["values"]["five_wickets"] == raw
    assert all(r["values"]["five_wickets"] >= 1 for r in res["rows"])


def test_maidens_match_on_the_fly_rule(db):
    """Persisted maidens equal the hybrid career engine's independent per-over computation."""
    from app.hybrid.career import _bb_bowling
    p = pid(db, "JM Anderson")
    res = run(db, "maidens", formats=["Test"], player_ids=[p], use_default_qualification=False)
    otf = sum(r["maidens"] for r in _bb_bowling(db, p) if r["format_class"] == "TEST")
    assert res["rows"][0]["values"]["maidens"] == otf


def test_odi_year_range_and_format_isolation(db):
    res = run(db, "runs", formats=["ODI"], nationality=["India"], venue_countries=["Australia"],
              date_from=date(2015, 1, 1), date_to=date(2020, 12, 31))
    assert res["coverage"]["first_date"] >= date(2015, 1, 1) and res["coverage"]["last_date"] <= date(2020, 12, 31)
    top = res["rows"][0]
    raw = raw_batting(db, top["player"]["id"], "ODI", ("australia",), "India",
                      extra="AND m.start_date BETWEEN '2015-01-01' AND '2020-12-31'")
    assert top["values"]["runs"] == raw["runs"]


def test_rate_metrics_respect_qualification(db):
    res = run(db, "batting_average", formats=["Test"], venue_countries=["England"])
    assert res["qualification"] == {"min_innings": 10}
    assert all(r["values"]["innings"] >= 10 for r in res["rows"])
    assert res["excluded_by_qualification"] > 0
    values = [r["values"]["batting_average"] for r in res["rows"]]
    assert values == sorted(values, reverse=True)
    eco = run(db, "economy", formats=["ODI"])
    vals = [r["values"]["economy"] for r in eco["rows"]]
    assert vals == sorted(vals)                       # lower is better


def test_retired_not_out_is_not_a_dismissal(db):
    bad = db.execute(text("SELECT COUNT(*) FROM wickets WHERE dismissal_type IN ('retired not out', 'retired hurt') "
                          "AND is_batter_dismissed")).scalar()
    assert bad == 0


def test_no_duplicate_canonical_innings(db):
    dupes = db.execute(text("""SELECT COUNT(*) FROM (SELECT c.id, b.innings_number, b.player_id FROM scouting_bat_innings b
        JOIN canonical_matches c ON c.match_id = b.match_id GROUP BY 1, 2, 3 HAVING COUNT(*) > 1) x""")).scalar()
    assert dupes == 0


def test_scorecard_only_match_counts_with_provenance(db):
    """A validated scorecard for a match with no deliveries is counted once, flagged, and missing balls stay unknown."""
    p = pid(db, KOHLI)
    india = db.execute(text("SELECT id FROM teams WHERE name = 'India'")).scalar()
    eng = db.execute(text("SELECT id FROM teams WHERE name = 'England'")).scalar()
    venue = db.execute(text("SELECT id FROM venues WHERE name ILIKE 'Lord%' LIMIT 1")).scalar()
    before = run(db, "runs", formats=["Test"], player_ids=[p], use_default_qualification=False)["rows"][0]["values"]
    nested = db.begin_nested()
    try:
        db.execute(text("""INSERT INTO canonical_matches (id, start_date, gender, match_format, format_class, venue_id,
              team1_id, team2_id, team1_name, team2_name, coverage_status, innings_available, deliveries_imported,
              source_count, missing_fields, coverage_notes, validation_status, result_type, created_at, updated_at)
            VALUES ('rec-test-cm', '1999-07-01', 'male', 'Test', 'TEST', :v, :e, :i, 'England', 'India',
              'SCORECARD_ONLY', 1, 0, 1, '[]', '[]', 'validated', 'draw', now(), now())"""), {"v": venue, "e": eng, "i": india})
        db.execute(text("""INSERT INTO match_source_refs (id, canonical_match_id, source_key, source_match_id, data_level,
              match_method, match_evidence, retrieved_at) VALUES ('rec-test-ref', 'rec-test-cm', 'test', 'x', 'scorecard',
              'primary', '{}', now())"""))
        db.execute(text("""INSERT INTO scorecard_innings (id, canonical_match_id, source_ref_id, innings_number,
              batting_team_name, batting_team_id, validation_status, validation_issues)
            VALUES ('rec-test-si', 'rec-test-cm', 'rec-test-ref', 2, 'India', :i, 'validated', '[]')"""), {"i": india})
        db.execute(text("""INSERT INTO scorecard_batting (id, scorecard_innings_id, canonical_match_id, player_id,
              identity_status, source_player_name, did_not_bat, runs, balls_faced, is_out)
            VALUES ('rec-test-sb', 'rec-test-si', 'rec-test-cm', :p, 'resolved', 'V Kohli', false, 101, NULL, true)"""),
                   {"p": p})
        engine.clear_cache()
        after = run(db, "runs", formats=["Test"], player_ids=[p], use_default_qualification=False)["rows"][0]
        v, status = after["values"], after["status"]
        assert v["runs"] == before["runs"] + 101
        assert v["innings"] == before["innings"] + 1 and v["matches"] == before["matches"] + 1
        assert v["hundreds"] == before["hundreds"] + 1
        assert v["balls"] == before["balls"]                     # unknown balls are not counted as zero
        assert status["strike_rate"] == "incomplete" and status["runs"] == "verified"
        assert after["provenance"]["scorecard_innings"] == 1
        assert any(f["code"] == "scorecard" for f in after["flags"])
        in_england = run(db, "runs", formats=["Test"], player_ids=[p], venue_countries=["England"],
                         use_default_qualification=False)["rows"][0]["values"]
        assert in_england["runs"] == 1096 + 101                  # geography comes from the scorecard match's venue
    finally:
        nested.rollback()
        db.rollback()
        engine.clear_cache()


def test_api_ask_and_player_endpoints():
    client = TestClient(app)
    r = client.post("/api/v1/records/ask", json={"question": "Most Test hundreds by Indians in SENA"})
    assert r.status_code == 200
    body = r.json()
    assert body["interpretation"]["ok"] and body["result"]["rows"][0]["player"]["name"] == KOHLI
    bad = client.post("/api/v1/records/ask", json={"question": "zzzz"}).json()
    assert bad["interpretation"]["ok"] is False and bad["result"] is None
    q = body["interpretation"]["query"]
    csv = client.post("/api/v1/records/search.csv", json=q)
    assert csv.status_code == 200 and csv.text.startswith("Rank,Player")
    opts = client.get("/api/v1/records/options?formats=Test").json()
    assert {"SENA", "SUBCONTINENT"} <= {g["id"] for g in opts["groups"]}
    assert "Wales" not in {c["name"] for c in opts["countries"]}     # folded into England


# ------------------------------------------------------------------ Statsguru-style filters

def _value(result, player_id, key="runs"):
    r = row_for(result, player_id)
    return r["values"][key] if r else 0


@pytest.mark.parametrize("field,options", [("bat_first", ["batting_first", "fielding_first"]),
                                           ("toss", ["won", "lost"])])
def test_toss_and_batting_order_partition_career(db, field, options):
    """Every match has a recorded toss, so the two halves must add back to the career exactly."""
    k = pid(db, KOHLI)
    total = _value(run(db, "runs", formats=["Test"], player_ids=[k]), k)
    parts = [_value(run(db, "runs", formats=["Test"], player_ids=[k], **{field: o}), k) for o in options]
    assert all(p > 0 for p in parts) and sum(parts) == total


def test_batting_positions_partition_and_match_raw(db):
    k = pid(db, KOHLI)
    total = _value(run(db, "runs", formats=["Test"], player_ids=[k]), k)
    top = _value(run(db, "runs", formats=["Test"], player_ids=[k], batting_position_from=1, batting_position_to=4), k)
    rest = _value(run(db, "runs", formats=["Test"], player_ids=[k], batting_position_from=5), k)
    assert top + rest == total and top > rest          # Kohli batted at 4 for most of his Test career
    # Independent count of lbw dismissals straight from the wickets table.
    raw_lbw = db.execute(text("""
        SELECT COUNT(DISTINCT d.innings_id) FROM wickets w JOIN deliveries d ON d.id = w.delivery_id
        JOIN match_innings mi ON mi.id = d.innings_id JOIN matches m ON m.id = mi.match_id
        WHERE w.player_out_id = :p AND w.dismissal_type = 'lbw' AND NOT mi.is_super_over AND m.match_format = 'Test' AND lower(m.gender) = 'male'
          AND m.id IN (SELECT match_id FROM canonical_matches WHERE match_id IS NOT NULL)"""), {"p": k}).scalar()
    lbw = _value(run(db, "innings", formats=["Test"], player_ids=[k], dismissal_types=["lbw"]), k, "innings")
    assert lbw == raw_lbw and lbw > 0


def test_runs_range_and_not_out_filters(db):
    k = pid(db, KOHLI)
    hundreds = _value(run(db, "hundreds", formats=["Test"], player_ids=[k]), k, "hundreds")
    innings_100 = _value(run(db, "innings", formats=["Test"], player_ids=[k], runs_from=100), k, "innings")
    assert innings_100 == hundreds
    not_outs = _value(run(db, "not_outs", formats=["Test"], player_ids=[k]), k, "not_outs")
    assert _value(run(db, "innings", formats=["Test"], player_ids=[k], dismissed="not_out"), k, "innings") == not_outs


def test_season_split_sums_to_combined(db):
    q = dict(formats=["T20"], tournament_query="Indian Premier League")
    combined = engine.run(db, RecordQuery(metric="wickets", filters=Filters(**q), limit=500))
    split = engine.run(db, RecordQuery(metric="wickets", aggregation="split", split_by="season", filters=Filters(**q), limit=500))
    assert sum(r["metric_value"] for g in split["groups"] for r in g["rows"]) == sum(r["metric_value"] for r in combined["rows"])


def test_debut_and_match_totals_published_records(db):
    debut = engine.run(db, RecordQuery(metric="innings_score", filters=Filters(formats=["Test"], career_match=["debut"]), limit=10))
    names = {(r["player"]["name"], r["metric_value"]) for r in debut["rows"]}
    assert ("DP Conway", "200") in names                       # 200 on debut, Lord's 2021
    assert all(r["match"]["date"] >= date(2006, 1, 1) for r in debut["rows"])   # no pre-coverage "debuts"
    match = engine.run(db, RecordQuery(metric="match_runs", filters=Filters(formats=["Test"]), limit=5))
    gill = next(r for r in match["rows"] if r["player"]["name"] == "Shubman Gill")
    assert gill["metric_value"] == "430" and gill["values"]["scores"] == "269 & 161"   # Edgbaston 2025


def test_innings_list_is_chronological(db):
    k = pid(db, KOHLI)
    res = engine.run(db, RecordQuery(metric="innings_score", order_by="date", sort_dir="asc",
                                     filters=Filters(formats=["Test"], player_ids=[k]), limit=500))
    dates = [r["match"]["date"] for r in res["rows"]]
    assert dates == sorted(dates) and res["total"] == len(dates) > 200


def test_exclude_nationality_partitions_a_venue(db):
    """Test wickets in India: by Indians + by everyone else = all wickets in India."""
    total = lambda **f: sum(r["metric_value"] for r in engine.run(db, RecordQuery(
        metric="wickets", limit=500, filters=Filters(formats=["Test"], venue_countries=["India"], **f)))["rows"])
    everyone, indians, others = total(), total(nationality=["India"]), total(exclude_nationality=["India"])
    assert indians + others == everyone and others > 0
    top = engine.run(db, RecordQuery(metric="wickets", filters=Filters(
        formats=["Test"], venue_countries=["India"], exclude_nationality=["India"], bowling_types=["spin"])))
    assert top["rows"][0]["player"]["name"] == "NM Lyon"
    assert all("India" not in r["teams"] for r in top["rows"])


# ------------------------------------------------------------------ age at start of match (dates of birth)

def test_age_filter_partitions_kohli_test_career(db):
    """Kohli was born 1988-11-05: 25-and-under plus 26-and-over must equal the whole career."""
    p = pid(db, KOHLI)
    if not db.execute(text("SELECT 1 FROM player_attributes WHERE player_id = :p AND attribute_type = 'date_of_birth'"),
                      {"p": p}).scalar():
        pytest.skip("no date of birth loaded (run scripts/enrich_wikidata_birth_dates.py)")
    base = dict(formats=["Test"], player_ids=[p], use_default_qualification=False)
    whole = run(db, "runs", **base)["rows"][0]["values"]
    young = run(db, "runs", age_to=25, **base)["rows"][0]["values"]
    older = run(db, "runs", age_from=26, **base)["rows"][0]["values"]
    for key in ("runs", "innings", "hundreds", "matches"):
        assert young[key] + older[key] == whole[key], key
    countries = [c for (c,) in db.execute(text("SELECT DISTINCT lower(country) FROM venues WHERE country IS NOT NULL"))]
    raw = raw_batting(db, p, "Test", countries, "India", extra="AND m.start_date < DATE '2014-11-05'")
    assert young["runs"] == raw["runs"] and young["innings"] == raw["innings"]


def test_age_filter_excludes_players_without_birth_date(db):
    res = run(db, "runs", formats=["Test"], age_to=60, limit=200)
    ids = [r["player"]["id"] for r in res["rows"]]
    with_dob = {pid_ for (pid_,) in db.execute(text(
        "SELECT DISTINCT player_id FROM player_attributes WHERE attribute_type = 'date_of_birth' AND player_id = ANY(:ids)"),
        {"ids": ids})}
    assert ids and set(ids) == with_dob
    assert any("date of birth" in (n["text"] if isinstance(n, dict) else n) for n in res["notes"])


@pytest.mark.parametrize("view", ["format", "season", "tournament", "ground", "team"])
def test_player_split_views_sum_to_combined(db, view):
    """Every profile split partitions the player's record: runs and innings add up to the combined line."""
    client = TestClient(app)
    body = {"player_id": pid(db, KOHLI), "filters": {"formats": ["Test", "ODI"]}, "disciplines": ["batting"]}
    whole = client.post("/api/v1/records/player", json={**body, "view": "combined"}).json()["disciplines"]["batting"]["rows"][0]["values"]
    rows = client.post("/api/v1/records/player", json={**body, "view": view}).json()["disciplines"]["batting"]["rows"]
    assert len(rows) >= (1 if view == "team" else 2)   # internationals: one team
    assert sum(r["values"]["runs"] for r in rows) == whole["runs"]
    assert sum(r["values"]["innings"] for r in rows) == whole["innings"]


def test_player_endpoint_uses_the_players_own_gender(db):
    """A women's player searched with the default (men's) filters still returns her record."""
    client = TestClient(app)
    p = db.execute(text("""
        SELECT a.player_id FROM match_appearances a JOIN canonical_matches c ON c.id = a.canonical_match_id
        WHERE lower(c.gender) = 'female' AND c.format_class = 'ODI' GROUP BY 1 ORDER BY count(*) DESC LIMIT 1""")).scalar()
    r = client.post("/api/v1/records/player", json={"player_id": p, "filters": {"formats": ["ODI"]}, "disciplines": ["batting"]}).json()
    assert r["player"]["gender"] == "female"
    assert r["disciplines"]["batting"]["rows"][0]["values"]["matches"] > 0


def test_profile_analytics_in_depth_conditions_match_records_engine(db):
    """The profile's in-depth filters give the same runs and innings as the records engine."""
    import base64
    import json
    client = TestClient(app)
    k = pid(db, KOHLI)
    cond = {"bat_first": "fielding_first", "results": ["won"]}
    enc = base64.b64encode(json.dumps(cond).encode()).decode().rstrip("=")
    prof = client.get(f"/api/v1/players/{k}/analytics", params={"format": "ODI", "conditions": enc}).json()["batting"]
    rec = client.post("/api/v1/records/player", json={"player_id": k, "filters": {"formats": ["ODI"], **cond},
                                                       "disciplines": ["batting"]}).json()
    row = rec["disciplines"]["batting"]["rows"][0]["values"]
    assert (prof["runs"], prof["innings"]) == (row["runs"], row["innings"])
    whole = client.get(f"/api/v1/players/{k}/analytics", params={"format": "ODI"}).json()["batting"]
    assert prof["runs"] < whole["runs"]


def test_profile_analytics_rejects_malformed_conditions(db):
    client = TestClient(app)
    r = client.get(f"/api/v1/players/{pid(db, KOHLI)}/analytics", params={"format": "ODI", "conditions": "not-json"})
    assert r.status_code == 422
