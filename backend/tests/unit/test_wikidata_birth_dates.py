from datetime import date

from app.hybrid import wikidata

HEADER = "item,cricinfo,dob,precision\n"


def test_parse_keeps_day_precision_and_drops_conflicts():
    body = HEADER + "\n".join([
        "http://www.wikidata.org/entity/Q1,100,1988-11-05T00:00:00Z,11",
        "http://www.wikidata.org/entity/Q1,100,1988-11-05T00:00:00Z,11",   # duplicate row: fine
        "http://www.wikidata.org/entity/Q2,200,1890-01-01T00:00:00Z,9",    # year precision only
        "http://www.wikidata.org/entity/Q3,300,1970-01-01T00:00:00Z,11",
        "http://www.wikidata.org/entity/Q3,300,1971-01-01T00:00:00Z,11",   # two dates: conflict
        "http://www.wikidata.org/entity/Q4,400,1980-01-01T00:00:00Z,11",
        "http://www.wikidata.org/entity/Q5,400,1980-01-01T00:00:00Z,11",   # two items: conflict
        "http://www.wikidata.org/entity/Q6,600,-0050-01-01T00:00:00Z,11",  # BCE
    ])
    records, stats = wikidata.parse_csv(body)
    assert records == {"100": wikidata.BirthRecord("Q1", date(1988, 11, 5))}
    assert stats["imprecise"] == 1 and stats["conflicting"] == 2 and stats["bad_date"] == 1


def test_plausible_age_window():
    born = date(1990, 6, 15)
    assert wikidata.plausible(born, date(2010, 1, 1), date(2030, 1, 1))
    assert not wikidata.plausible(born, date(2003, 6, 14), None)    # 12 at first match
    assert wikidata.plausible(born, date(2003, 6, 15), None)        # 13th birthday
    assert not wikidata.plausible(born, None, date(2046, 6, 15))    # 56
    assert wikidata.plausible(born, None, None)
