import pytest

from app.hybrid.bowling_styles import WikidataIndex, infobox_bowling, parse_style, resolve


@pytest.mark.parametrize("raw, style, category", [
    ("Right-arm off break", "Right-arm Off Break", "Spin"),
    ("Right arm offbreak", "Right-arm Off Break", "Spin"),
    ("Off spin", "Right-arm Off Break", "Spin"),
    ("Slow left-arm orthodox", "Left-arm Orthodox", "Spin"),
    ("Left-arm orthodox spin", "Left-arm Orthodox", "Spin"),
    ("Right-arm leg break googly", "Right-arm Leg Break", "Spin"),
    ("Legbreak", "Right-arm Leg Break", "Spin"),
    ("Left-arm unorthodox spin", "Left-arm Chinaman / Left-arm Unorthodox", "Spin"),
    ("Left-arm wrist spin", "Left-arm Wrist Spin", "Spin"),
    ("Right-arm fast-medium", "Right-arm Fast-Medium", "Pace"),
    ("Right arm fast medium", "Right-arm Fast-Medium", "Pace"),
    ("Left-arm medium-fast", "Left-arm Medium-Fast", "Pace"),
    ("Right-arm medium pace", "Right-arm Medium", "Pace"),
    ("Right-arm fast", "Right-arm Fast", "Pace"),
    ("Left-arm slow-medium", "Left-arm Medium-Slow", "Pace"),
    ("Left-arm off spinner", "Left-arm Orthodox", "Spin"),
    ("Right-arm finger spin", "Right-arm Off Break", "Spin"),
    ("Right-arm rapid", "Right-arm Fast", "Pace"),
])
def test_parses_common_infobox_styles(raw, style, category):
    parsed = parse_style(raw)
    assert (parsed.style, parsed.category) == (style, category)
    assert parsed.raw == raw


def test_first_listed_style_is_primary():
    parsed = parse_style("Right-arm medium; Right-arm off break")
    assert parsed.style == "Right-arm Medium"
    assert parse_style("Right-arm off break, leg break").style == "Right-arm Off Break"


def test_arm_carries_over_to_later_segments():
    assert parse_style("Left-arm; medium").style == "Left-arm Medium"


def test_pace_without_arm_keeps_category_only():
    parsed = parse_style("Fast-medium")
    assert parsed.category == "Pace" and parsed.style is None and parsed.speed == "Fast-Medium"


@pytest.mark.parametrize("raw", ["", None, "N/A", "–", "Right-arm slow", "Right-arm", "Unknown"])
def test_does_not_guess(raw):
    parsed = parse_style(raw)
    assert parsed.style is None and parsed.category is None


def test_infobox_cleanup():
    wikitext = """{{Infobox cricketer
| name = Someone
| batting = Right-handed
| bowling = Right-arm [[off break|off-break]]<ref name="x">{{cite web|url=a}}</ref><br />[[Leg break]]
| role = [[Bowler]]
}}"""
    assert infobox_bowling(wikitext) == "Right-arm off-break; Leg break"
    assert parse_style(infobox_bowling(wikitext)).style == "Right-arm Off Break"
    assert infobox_bowling("| bowling = {{nowrap|Slow left-arm [[orthodox]]}}") == "Slow left-arm orthodox"
    assert infobox_bowling("no infobox here") is None
    assert infobox_bowling("| bowling = <!-- unknown -->\n| role = x") is None


def test_resolve_prefers_wikipedia_and_flags_conflicts():
    idx = WikidataIndex(articles={"1": {"A"}, "2": {"B"}}, styles={"1": {"leg break"}}, qids={"1": {"Q1"}})
    texts = {"A": "| bowling = Right-arm fast", "B": "| bowling = Right-arm off break"}
    got, reason = resolve(["1"], idx, texts)
    assert reason == "ok" and got.style.style == "Right-arm Fast" and got.source == "Wikipedia (en): A"
    assert resolve(["1", "2"], idx, texts) == (None, "conflicting")
    got, _ = resolve(["1"], idx, {"A": ""})
    assert got.style.style == "Right-arm Leg Break" and got.source == "Wikidata Q1"
    assert resolve(["9"], idx, texts) == (None, "no_source")
