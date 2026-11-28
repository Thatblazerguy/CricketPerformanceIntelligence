"""Bowling styles from English Wikipedia infoboxes and Wikidata, joined on ESPNcricinfo IDs.

Wikidata links about 32,000 cricketers to their ESPNcricinfo player ID (P2697),
and most of those items also link to an English Wikipedia article. That article's
``{{Infobox cricketer}}`` carries a free-text ``bowling`` field such as
``Right-arm [[off break]]`` or ``Slow left-arm orthodox``. Wikidata's own
bowling-style property (P2545) is used only when no infobox value parses, since
it covers ~1,200 players and is usually less specific (``leg break``, ``fast bowling``).

Parsed values use the same canonical labels as ``scripts.import_player_bowling_styles``.
A text that names no recognisable style is not guessed: it may still yield a
category (Pace/Spin) or an arm, or nothing at all. When a player lists several
styles ("Right-arm medium, off break") the first one is taken as the primary style.

Wikipedia text is CC BY-SA; only the short factual style label is stored, with the
article title as its source.
"""
from __future__ import annotations

import csv
import io
import re
import urllib.parse
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

SPARQL_URL = "https://query.wikidata.org/sparql"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
USER_AGENT = "CricketPerformanceIntelligence-bowling-enrichment/1.0 (Cricsheet + Wikidata + Wikipedia join)"
WIKIPEDIA_SOURCE_PREFIX = "Wikipedia (en): "
WIKIDATA_SOURCE_PREFIX = "Wikidata "
CONFIDENCE = "medium"
ATTRIBUTES = ("bowling_style", "bowling_type", "bowling_arm", "bowling_speed_category", "bowling_style_source_value")

QUERY = """
SELECT ?item ?cricinfo ?styleLabel ?article WHERE {
  ?item wdt:P2697 ?cricinfo .
  OPTIONAL { ?item wdt:P2545 ?style . ?style rdfs:label ?styleLabel FILTER(lang(?styleLabel) = "en") }
  OPTIONAL { ?article schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> }
}
"""


@dataclass(frozen=True)
class Style:
    raw: str
    category: Optional[str] = None   # Pace / Spin
    style: Optional[str] = None      # canonical label, e.g. "Right-arm Off Break"
    arm: Optional[str] = None        # right-arm / left-arm
    speed: Optional[str] = None      # Fast, Fast-Medium, Medium-Fast, Medium, Medium-Slow

    @property
    def useful(self) -> bool:
        return bool(self.style or self.category)


# --------------------------------------------------------------------------- wikitext cleanup

_INFOBOX_FIELD = re.compile(r"^\s*\|\s*bowling\s*=(.*)$", re.IGNORECASE | re.MULTILINE)
_REF = re.compile(r"<ref[^>/]*/>|<ref[^>]*>.*?</ref>", re.IGNORECASE | re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_LINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def _strip_templates(value: str) -> str:
    # {{nowrap|Right-arm [[off break]]}} -> Right-arm off break; {{citation needed}} -> ""
    for _ in range(5):
        new = re.sub(r"\{\{\s*(?:nowrap|nobr|small|nowrap begin|ubl|unbulleted list|plainlist|hlist|flatlist)\s*\|([^{}]*)\}\}",
                     lambda m: m.group(1).replace("|", "; "), value, flags=re.IGNORECASE)
        new = re.sub(r"\{\{[^{}]*\}\}", "", new)
        if new == value:
            break
        value = new
    return value


def infobox_bowling(wikitext: str) -> Optional[str]:
    """The cleaned ``bowling`` field of a cricketer infobox, or None."""
    if not wikitext:
        return None
    text_ = _COMMENT.sub("", wikitext)
    match = _INFOBOX_FIELD.search(text_)
    if not match:
        return None
    value = match.group(1)
    value = _REF.sub("", value)
    value = _strip_templates(value)
    value = _LINK.sub(r"\1", value)
    value = _BR.sub("; ", value)
    value = _TAG.sub("", value)
    value = value.replace("'''", "").replace("''", "").replace("&nbsp;", " ")
    value = " ".join(value.split()).strip(" ;,*-–—")
    return value or None


# --------------------------------------------------------------------------- style parsing

_NOT_A_STYLE = re.compile(r"^(?:n/?a|none|unknown|did not bowl|-|–|—|\?)$", re.IGNORECASE)


def _arm(seg: str) -> Optional[str]:
    if re.search(r"\bleft[\s-]*arm|\bleft\b|\bsla\b", seg):
        return "left-arm"
    if re.search(r"\bright[\s-]*arm|\bright\b", seg):
        return "right-arm"
    return None


def _speed(seg: str) -> Optional[str]:
    s = seg.replace(" ", "-")
    if re.search(r"fast-?medium", s):
        return "Fast-Medium"
    if re.search(r"medium-?fast", s):
        return "Medium-Fast"
    if re.search(r"medium-?slow|slow-?medium", s):
        return "Medium-Slow"
    if re.search(r"\bmedium\b", seg):
        return "Medium"
    if re.search(r"\bfast\b|\bexpress\b|\brapid\b", seg):
        return "Fast"
    return None


def _parse_segment(seg: str, arm_hint: Optional[str]) -> Style:
    raw = seg
    seg = " " + seg.casefold().replace("–", "-").replace("—", "-") + " "
    arm = _arm(seg) or arm_hint

    def spin(label: str, arm_: str) -> Style:
        return Style(raw, "Spin", label, arm_, None)

    if re.search(r"\bun-?orthodox|chinaman|wrist[\s-]*spin", seg):
        if "wrist" in seg and arm == "left-arm":  # same split as scripts.import_player_bowling_styles
            return spin("Left-arm Wrist Spin", "left-arm")
        if arm == "left-arm" or "chinaman" in seg:
            return spin("Left-arm Chinaman / Left-arm Unorthodox", "left-arm")
        if arm == "right-arm":
            return spin("Right-arm Wrist Spin", "right-arm")
        return Style(raw, "Spin")
    if re.search(r"\borthodox\b|slow left[\s-]*arm|\bsla\b", seg):
        return spin("Left-arm Orthodox", "left-arm")
    if re.search(r"leg[\s-]*(?:break|spin)|legbreak|legspin|googly", seg):
        return spin("Left-arm Wrist Spin", "left-arm") if arm == "left-arm" else spin("Right-arm Leg Break", "right-arm")
    if re.search(r"off[\s-]*(?:break|spin)|offbreak|offspin|finger[\s-]*spin", seg):
        # Left-arm finger spin turning away from the right-hander is orthodox spin.
        if arm == "left-arm":
            return spin("Left-arm Orthodox", "left-arm")
        return spin("Right-arm Off Break", "right-arm")
    if re.search(r"\bspin\b|\bspinner\b", seg):
        return Style(raw, "Spin", None, arm, None)

    speed = _speed(seg)
    if speed or re.search(r"\bseam|\bswing|\bpace\b", seg):
        label = f"{'Right' if arm == 'right-arm' else 'Left'}-arm {speed}" if arm and speed else None
        return Style(raw, "Pace", label, arm, speed)
    # "Right-arm slow", "Right-arm" alone and similar texts name no style.
    return Style(raw, None, None, arm, None)


def parse_style(raw: Optional[str]) -> Style:
    """Parse a free-text bowling description into canonical fields; never guesses a subtype."""
    value = (raw or "").strip()
    if not value or _NOT_A_STYLE.match(value):
        return Style(value)
    segments = [s.strip() for s in re.split(r";|,|\band\b|\bor\b|/|\n|\(", value) if s.strip(" )")]
    arm_hint = None
    first_partial: Optional[Style] = None
    for seg in segments:
        parsed = _parse_segment(seg.strip(" )"), arm_hint)
        arm_hint = parsed.arm or arm_hint
        if parsed.style:
            return Style(value, parsed.category, parsed.style, parsed.arm, parsed.speed)
        if parsed.category and first_partial is None:
            first_partial = parsed
    if first_partial:
        return Style(value, first_partial.category, None, first_partial.arm, first_partial.speed)
    return Style(value, None, None, arm_hint, None)


# --------------------------------------------------------------------------- Wikidata index

@dataclass
class WikidataIndex:
    articles: Dict[str, set]   # cricinfo id -> enwiki titles
    styles: Dict[str, set]     # cricinfo id -> Wikidata P2545 labels
    qids: Dict[str, set]       # cricinfo id -> QIDs


def parse_wikidata_csv(body: str) -> WikidataIndex:
    idx = WikidataIndex({}, {}, {})
    for row in csv.DictReader(io.StringIO(body)):
        cricinfo = (row.get("cricinfo") or "").strip()
        if not cricinfo:
            continue
        qid = (row.get("item") or "").rsplit("/", 1)[-1]
        if qid:
            idx.qids.setdefault(cricinfo, set()).add(qid)
        article = (row.get("article") or "").strip()
        if article and "/wiki/" in article:
            title = urllib.parse.unquote(article.rsplit("/wiki/", 1)[1]).replace("_", " ")
            idx.articles.setdefault(cricinfo, set()).add(title)
        label = (row.get("styleLabel") or "").strip()
        if label:
            idx.styles.setdefault(cricinfo, set()).add(label)
    return idx


def fetch_wikidata_csv(timeout: float = 300.0) -> str:
    import httpx

    resp = httpx.get(SPARQL_URL, params={"query": QUERY},
                     headers={"Accept": "text/csv", "User-Agent": USER_AGENT}, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def fetch_wikitext(titles: Iterable[str], cache: Optional[Dict[str, str]] = None, batch: int = 50,
                   pause: float = 0.5, progress=None) -> Dict[str, str]:
    """Wikitext for each title (redirects followed), batched 50 per API call. Missing pages -> ''."""
    import time

    import httpx

    out: Dict[str, str] = dict(cache or {})
    todo = sorted({t for t in titles if t not in out})
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60) as client:
        for i in range(0, len(todo), batch):
            chunk = todo[i:i + batch]
            resp = None
            for attempt in range(5):
                resp = client.get(WIKIPEDIA_API, params={
                    "action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                    "format": "json", "formatversion": "2", "redirects": "1", "titles": "|".join(chunk)})
                if resp.status_code == 200:
                    break
                time.sleep(5 * (attempt + 1))
            resp.raise_for_status()
            data = resp.json()["query"]
            norm = {x["from"]: x["to"] for x in data.get("normalized", [])}
            redir = {x["from"]: x["to"] for x in data.get("redirects", [])}
            pages = {p["title"]: ((p.get("revisions") or [{}])[0].get("slots", {}).get("main", {}).get("content", ""))
                     for p in data.get("pages", [])}
            for title in chunk:
                key = norm.get(title, title)
                key = redir.get(key, key)
                out[title] = pages.get(key, "")
            if progress:
                progress(min(i + batch, len(todo)), len(todo))
            time.sleep(pause)
    return out


# --------------------------------------------------------------------------- resolution and writes

@dataclass(frozen=True)
class Resolved:
    style: Style
    source: str


def resolve(cricinfo_ids: Iterable[str], idx: WikidataIndex, wikitext: Mapping[str, str]) -> Tuple[Optional[Resolved], str]:
    """Pick one style for a player from all of their cricinfo IDs. Returns (result, reason)."""
    wiki: List[Resolved] = []
    wd: List[Resolved] = []
    for cid in cricinfo_ids:
        for title in sorted(idx.articles.get(cid, ())):
            parsed = parse_style(infobox_bowling(wikitext.get(title, "")))
            if parsed.useful:
                wiki.append(Resolved(parsed, WIKIPEDIA_SOURCE_PREFIX + title))
        for label in sorted(idx.styles.get(cid, ())):
            parsed = parse_style(label)
            if parsed.useful:
                qid = sorted(idx.qids.get(cid, {""}))[0]
                wd.append(Resolved(parsed, WIKIDATA_SOURCE_PREFIX + qid))
    for candidates in (wiki, wd):
        if not candidates:
            continue
        keys = {(c.style.style, c.style.category) for c in candidates}
        if len(keys) > 1:
            specific = {k for k in keys if k[0]}
            categories = {k[1] for k in keys}
            if len(specific) == 1 and len(categories) == 1:
                return next(c for c in candidates if c.style.style), "ok"
            return None, "conflicting"
        return candidates[0], "ok"
    return None, "no_source"


def apply_styles(db: Session, idx: WikidataIndex, wikitext: Mapping[str, str], bowlers_only: bool = True) -> Dict[str, int]:
    """Replace Wikipedia/Wikidata-sourced bowling attributes and fill bowlers lacking a specific style.

    Attributes from other sources (curated CSVs, auction data) are never touched; a player who
    already has a specific non-Wikipedia style is skipped, and for others only the attribute
    kinds they lack are written.
    """
    db.execute(text("""DELETE FROM player_attributes WHERE attribute_type IN :kinds
                       AND (source LIKE :wp OR source LIKE :wd)""").bindparams(bindparam("kinds", expanding=True)),
        {"kinds": list(ATTRIBUTES), "wp": WIKIPEDIA_SOURCE_PREFIX + "%", "wd": WIKIDATA_SOURCE_PREFIX + "Q%"})

    scope = "JOIN (SELECT DISTINCT bowler_id FROM deliveries) b ON b.bowler_id = e.player_id" if bowlers_only else ""
    links = db.execute(text(f"""SELECT e.player_id, e.external_id FROM player_external_ids e {scope}
                                WHERE e.id_scheme = 'cricinfo'""")).all()
    by_player: Dict[str, set] = {}
    for pid, cid in links:
        by_player.setdefault(pid, set()).add(cid)

    existing: Dict[str, set] = {}
    for pid, kind, value in db.execute(text("""SELECT player_id, attribute_type, attribute_value FROM player_attributes
                                               WHERE attribute_type IN ('bowling_style','bowling_type','bowling_arm',
                                                     'bowling_speed_category','bowling_style_source_value')""")).all():
        if kind == "bowling_style" and (value or "").strip() in ("", "Other / Unclassified"):
            continue
        if value and value.strip().casefold() not in ("unknown", "not available"):
            existing.setdefault(pid, set()).add(kind)

    stats = {"players_considered": 0, "already_specific": 0, "written_specific": 0, "written_category_only": 0,
             "conflicting": 0, "no_source": 0, "from_wikipedia": 0, "from_wikidata": 0}
    rows = []
    for pid, cids in by_player.items():
        stats["players_considered"] += 1
        have = existing.get(pid, set())
        if "bowling_style" in have:
            stats["already_specific"] += 1
            continue
        result, reason = resolve(cids, idx, wikitext)
        if result is None:
            stats[reason] += 1
            continue
        s = result.style
        values = {"bowling_style_source_value": s.raw, "bowling_style": s.style, "bowling_type": s.category,
                  "bowling_arm": s.arm, "bowling_speed_category": s.speed}
        for kind, value in values.items():
            if value and kind not in have:
                rows.append({"pid": pid, "kind": kind, "v": value[:255], "src": result.source[:255], "conf": CONFIDENCE})
        stats["written_specific" if s.style else "written_category_only"] += 1
        stats["from_wikipedia" if result.source.startswith(WIKIPEDIA_SOURCE_PREFIX) else "from_wikidata"] += 1
    for i in range(0, len(rows), 5000):
        db.execute(text("""INSERT INTO player_attributes
                             (id, player_id, attribute_type, attribute_value, source, confidence, updated_at)
                           VALUES (gen_random_uuid()::text, :pid, :kind, :v, :src, :conf, now())"""),
                   rows[i:i + 5000])
    stats["attribute_rows_written"] = len(rows)
    return stats
