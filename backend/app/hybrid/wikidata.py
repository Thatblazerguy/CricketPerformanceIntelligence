"""Dates of birth from Wikidata, joined on ESPNcricinfo player IDs.

Wikidata stores the ESPNcricinfo player ID (property P2697) on about 32,000
cricketers, and a date of birth (P569) on nearly all of them. Cricsheet's people
register gives most CPI players a ``cricinfo`` external ID, so the two join
exactly, with no name matching.

Only day-precision dates are kept (Wikidata also holds "1890" or "March 1890"),
and a player whose Wikidata entries disagree is skipped rather than guessed.
Wikidata data is CC0, so it can be stored and redistributed freely.

Wikidata has handedness for only a few dozen cricketers and no batting-side
property, so it is not a source for batting hand.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

SPARQL_URL = "https://query.wikidata.org/sparql"
USER_AGENT = "CricketPerformanceIntelligence-bio-enrichment/1.0 (Cricsheet + Wikidata join)"
SOURCE_PREFIX = "Wikidata "
CONFIDENCE = "medium"
DAY_PRECISION = 11

QUERY = """
SELECT ?item ?cricinfo ?dob ?precision WHERE {
  ?item wdt:P2697 ?cricinfo .
  ?item p:P569 ?st .
  ?st psv:P569 ?node .
  ?node wikibase:timeValue ?dob ; wikibase:timePrecision ?precision .
  FILTER NOT EXISTS { ?st wikibase:rank wikibase:DeprecatedRank }
}
"""


@dataclass(frozen=True)
class BirthRecord:
    qid: str
    date_of_birth: date


def parse_rows(rows: Iterable[Mapping[str, str]]) -> Tuple[Dict[str, BirthRecord], Dict[str, int]]:
    """Map cricinfo ID -> BirthRecord from SPARQL result rows (item, cricinfo, dob, precision).

    A cricinfo ID is dropped when it maps to more than one Wikidata item or to
    more than one distinct day-precision date.
    """
    seen: Dict[str, set] = {}
    stats = {"rows": 0, "imprecise": 0, "bad_date": 0, "conflicting": 0}
    for row in rows:
        stats["rows"] += 1
        cricinfo = (row.get("cricinfo") or "").strip()
        qid = (row.get("item") or "").rsplit("/", 1)[-1]
        if not cricinfo or not qid:
            continue
        try:
            precision = int(row.get("precision") or 0)
        except ValueError:
            precision = 0
        if precision < DAY_PRECISION:
            stats["imprecise"] += 1
            continue
        dob = _parse_time(row.get("dob") or "")
        if dob is None:
            stats["bad_date"] += 1
            continue
        seen.setdefault(cricinfo, set()).add((qid, dob))
    out: Dict[str, BirthRecord] = {}
    for cricinfo, values in seen.items():
        qids = {q for q, _ in values}
        dates = {d for _, d in values}
        if len(qids) != 1 or len(dates) != 1:
            stats["conflicting"] += 1
            continue
        out[cricinfo] = BirthRecord(qid=qids.pop(), date_of_birth=dates.pop())
    stats["usable"] = len(out)
    return out, stats


def parse_csv(body: str) -> Tuple[Dict[str, BirthRecord], Dict[str, int]]:
    return parse_rows(csv.DictReader(io.StringIO(body)))


def _parse_time(value: str) -> Optional[date]:
    # Wikidata timeValue in CSV: "1988-11-05T00:00:00Z" (BCE dates start with "-").
    value = value.strip()
    if not value or value.startswith("-"):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def fetch_csv(timeout: float = 180.0) -> str:
    import httpx  # imported lazily so the parser stays importable without network deps

    resp = httpx.get(SPARQL_URL, params={"query": QUERY},
                     headers={"Accept": "text/csv", "User-Agent": USER_AGENT}, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def apply_birth_dates(db: Session, records: Mapping[str, BirthRecord]) -> Dict[str, int]:
    """Replace all Wikidata-sourced date_of_birth attributes with ``records``.

    Rows from other sources (e.g. BCCI, confidence 'high') are left untouched and
    still win in the player directory, which ranks by confidence.
    """
    links: List[Tuple[str, str]] = db.execute(text(
        "SELECT player_id, external_id FROM player_external_ids WHERE id_scheme = 'cricinfo'")).all()
    by_player: Dict[str, BirthRecord] = {}
    ambiguous = set()
    for pid, cricinfo in links:
        rec = records.get(cricinfo)
        if rec is None:
            continue
        prior = by_player.get(pid)
        if prior is not None and prior.date_of_birth != rec.date_of_birth:
            ambiguous.add(pid)
        by_player[pid] = rec
    for pid in ambiguous:
        by_player.pop(pid, None)

    # Wikidata sometimes attaches a cricinfo ID to a namesake (e.g. a 1923-born "Tom Latham"), and
    # CPI can hold namesakes under one id. Drop dates that are impossible for the matches played.
    spans = {pid: (first, last) for pid, first, last in db.execute(text("""
        SELECT a.player_id, MIN(c.start_date), MAX(c.start_date) FROM match_appearances a
        JOIN canonical_matches c ON c.id = a.canonical_match_id GROUP BY a.player_id""")).all()}
    implausible = [pid for pid, rec in by_player.items()
                   if pid in spans and not plausible(rec.date_of_birth, *spans[pid])]
    for pid in implausible:
        by_player.pop(pid)

    db.execute(text("DELETE FROM player_attributes WHERE attribute_type = 'date_of_birth' AND source LIKE :p"),
               {"p": SOURCE_PREFIX + "Q%"})
    rows = [{"pid": pid, "v": rec.date_of_birth.isoformat(), "src": SOURCE_PREFIX + rec.qid, "conf": CONFIDENCE}
            for pid, rec in by_player.items()]
    for i in range(0, len(rows), 5000):
        db.execute(text("""INSERT INTO player_attributes
                             (id, player_id, attribute_type, attribute_value, source, confidence, updated_at)
                           VALUES (gen_random_uuid()::text, :pid, 'date_of_birth', :v, :src, :conf, now())"""),
                   rows[i:i + 5000])
    return {"cricinfo_links": len(links), "players_written": len(rows), "ambiguous_players": len(ambiguous),
            "implausible_players": len(implausible)}


MIN_AGE, MAX_AGE = 13, 55


def _years_between(born: date, on: date) -> int:
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def plausible(born: date, first_match: Optional[date], last_match: Optional[date]) -> bool:
    """True when the player is MIN_AGE..MAX_AGE (whole years) in every recorded match."""
    if first_match and _years_between(born, first_match) < MIN_AGE:
        return False
    if last_match and _years_between(born, last_match) > MAX_AGE:
        return False
    return True
