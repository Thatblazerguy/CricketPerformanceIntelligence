"""Records chatbot: the local model only rephrases; answers are templated from engine rows."""
from app.records import assistant


def _ranking():
    row = lambda name, v, rank: {"rank": rank, "tied": False, "player": {"id": name, "name": name},
                                 "metric_value": v, "values": {"wickets": v}, "status": {"wickets": "verified"}}
    return {"kind": "player", "metric": {"key": "wickets", "label": "Wickets", "kind": "count", "format": "int",
                                         "higher_is_better": True},
            "sort_dir": "desc", "rows": [row("R Ashwin", 378, 1), row("Ravindra Jadeja", 250, 2)],
            "qualification": {}, "excluded_by_qualification": 0}


def _parsed(player_ids=None):
    return {"ok": True, "query": {"filters": {"player_ids": player_ids or []}},
            "chips": [{"field": "formats", "value": "Test"}, {"field": "venue_countries", "value": "India"}]}


def test_summary_uses_only_engine_figures():
    text = assistant.summarise(_ranking(), _parsed())
    assert text.startswith("R Ashwin has the most wickets (Test, in India): 378.")
    assert "Ravindra Jadeja 250" in text


def test_follow_up_detection():
    assert assistant.FOLLOW_UP.search("what about england?")
    assert assistant.FOLLOW_UP.search("only since 2015")
    assert not assistant.FOLLOW_UP.search("Most Test wickets by spinners in India")


def test_offline_model_falls_back_to_rules(monkeypatch):
    monkeypatch.setattr(assistant, "status", lambda force=False: {"available": False, "model": "x", "reason": "offline"})
    r = assistant.chat(None, "tell me something cool", [])
    assert r["result"] is None and "offline" in r["answer"]


def test_dropped_conditions_are_kept():
    """A rephrasing that loses "spinners" or "non-Indian" gets them back from the user's own words."""
    direct = {"ok": False, "partial_filters": {"bowling_types": ["spin"], "exclude_nationality": ["India"],
                                               "venue_countries": ["India"], "gender": "male"},
              "chips": [{"field": "bowling_types", "label": "Bowling type", "value": "Spin", "source": "query"},
                        {"field": "exclude_nationality", "label": "Excluding players from", "value": "India", "source": "query"}]}
    candidate = {"ok": True, "chips": [], "query": {"metric": "wickets",
                 "filters": {"formats": ["Test"], "venue_countries": ["India"]}}}
    kept = assistant._carry_over(direct, candidate)
    f = candidate["query"]["filters"]
    assert f["bowling_types"] == ["spin"] and f["exclude_nationality"] == ["India"]
    assert len(kept) == 2 and len(candidate["chips"]) == 2


def test_scope_reads_naturally():
    parsed = {"chips": [{"field": "formats", "value": "Test"}, {"field": "bowling_types", "value": "Spin"},
                        {"field": "venue_countries", "value": "India"}, {"field": "exclude_nationality", "value": "India"},
                        {"field": "gender", "value": "Men"}]}
    assert assistant._scope(parsed) == "Test, spin bowlers, in India, by players not from India"
