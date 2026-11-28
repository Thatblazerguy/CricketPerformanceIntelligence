"""Records Explorer and Advanced Player Search API.

Both features call the same engine (``app.records.engine``) with the same
structured query (``app.records.query.RecordQuery``). Natural language is only
ever turned into that query; statistics always come from the engine.
"""
from __future__ import annotations

import csv
import io
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.records import assistant, catalog, engine, geography, interpreter
from app.records.query import Filters, RecordQuery

router = APIRouter(prefix="/records")


class InterpretRequest(BaseModel):
    question: str = Field(..., max_length=400)


@router.post("/interpret")
def interpret(body: InterpretRequest, db: Session = Depends(get_db)):
    """Natural language -> structured query + interpretation chips (no statistics)."""
    return interpreter.interpret(db, body.question)


@router.post("/search")
def search(q: RecordQuery, db: Session = Depends(get_db)):
    try:
        return engine.run(db, q)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/ask")
def ask(body: InterpretRequest, db: Session = Depends(get_db)):
    """Interpret and run in one call. The interpretation is returned so the UI can show and edit it."""
    parsed = interpreter.interpret(db, body.question)
    if not parsed.get("ok"):
        return {"interpretation": parsed, "result": None}
    try:
        q = RecordQuery.model_validate(parsed["query"])
    except ValidationError as exc:
        return {"interpretation": {**parsed, "ok": False, "error": str(exc)}, "result": None}
    return {"interpretation": parsed, "result": engine.run(db, q)}


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field("", max_length=2000)
    question: Optional[str] = Field(None, max_length=400)   # the search an assistant turn actually ran


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=400)
    history: List[ChatTurn] = Field(default_factory=list, max_length=20)


@router.post("/chat")
def chat(body: ChatRequest, db: Session = Depends(get_db)):
    """Conversational search. A local model may rephrase the question; the engine computes every figure."""
    return assistant.chat(db, body.message, [t.model_dump() for t in body.history[-10:]])


@router.get("/chat/status")
def chat_status():
    return assistant.status(force=True)


def _csv_value(v):
    if v is None:
        return ""
    return v


@router.post("/search.csv")
def search_csv(q: RecordQuery, db: Session = Depends(get_db)):
    """The same rows as /search, flattened for spreadsheets. Exports up to 500 rows."""
    q = q.model_copy(update={"limit": 500, "offset": 0})
    result = engine.run(db, q)
    buf = io.StringIO()
    w = csv.writer(buf)
    if result["kind"] == "player":
        cols = [c["key"] for c in result["columns"]]
        labels = [c["label"] for c in result["columns"]]
        group_rows = ([(None, r) for r in result.get("rows", [])] if q.aggregation != "split"
                      else [(g["group"], r) for g in result["groups"] for r in g["rows"]])
        head = ["Rank"] + (["Group"] if q.aggregation == "split" else []) + ["Player", "Nationality", "Teams"] + labels \
            + ["Incomplete metrics", "Coverage notes"]
        w.writerow(head)
        for group, r in group_rows:
            incomplete = [k for k, s in r["status"].items() if s != "verified"]
            w.writerow([r["rank"]] + ([group] if q.aggregation == "split" else [])
                       + [r["player"]["name"], r["player"].get("nationality") or "", "; ".join(r["teams"])]
                       + [_csv_value(r["values"].get(c)) for c in cols]
                       + ["; ".join(incomplete), " | ".join(fl["text"] for fl in r["flags"])])
    else:
        keys = sorted({k for r in result["rows"] for k in r["values"]})
        w.writerow(["Rank", "Player", result["metric"]["label"], *keys, "Date", "Format", "Team", "Opposition",
                    "Venue", "Country", "Series", "Source"])
        for r in result["rows"]:
            mt = r["match"]
            w.writerow([r["rank"], r["player"]["name"], r["metric_value"], *[_csv_value(r["values"].get(k)) for k in keys],
                        mt["date"], mt["format"], mt["team"], mt["opposition"], mt["venue"], mt["venue_country"],
                        mt["tournament"] or "", r["provenance"]])
    for n in result["notes"]:
        w.writerow([])
        w.writerow([f"Note: {n['text']}"])
    buf.seek(0)
    name = f"cpi-records-{q.metric}.csv"
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------------------------------------------------------- advanced player search

PlayerView = Literal["combined", "country", "career", "home", "away", "neutral", "relation", "opposition", "year",
                     "format", "season", "tournament", "ground", "team"]
_SPLIT_VIEWS = {"relation": "venue_relation", "opposition": "opposition", "year": "year", "format": "format",
                "season": "season", "tournament": "tournament", "ground": "ground", "team": "team"}


class PlayerSplitRequest(BaseModel):
    player_id: str
    filters: Filters = Field(default_factory=Filters)
    view: PlayerView = "combined"
    disciplines: List[Literal["batting", "bowling", "fielding"]] = Field(default_factory=lambda: ["batting", "bowling", "fielding"])


_GEO_FIELDS = ("venue_countries", "venue_groups", "venue_relation", "venue_ids", "opposition")
_PLAYER_METRIC = {"batting": "innings", "bowling": "bowl_innings", "fielding": "dismissals"}
_PLAYER_COLUMNS = {
    "batting": ["matches", "innings", "not_outs", "runs", "balls", "highest_score", "batting_average", "strike_rate",
                "hundreds", "double_hundreds", "fifties", "ducks", "fours", "sixes", "boundary_pct"],
    "bowling": ["bowl_matches", "bowl_innings", "overs", "maidens", "runs_conceded", "wickets", "best_bowling",
                "best_match", "bowling_average", "economy", "bowling_strike_rate", "four_wickets", "five_wickets",
                "ten_wickets", "dot_pct"],
    "fielding": ["field_matches", "catches", "stumpings", "run_outs", "dismissals"],
}


@router.post("/player")
def player_splits(body: PlayerSplitRequest, db: Session = Depends(get_db)):
    """One player's batting / bowling / fielding under any filters, in the chosen view.

    combined: one line for the selected conditions. country: one line per venue country.
    career: the selected formats with every other condition removed. home/away/neutral: the
    selected conditions restricted to that venue relation (geographic filters removed, as they
    would contradict it). relation/opposition/year: one line per group.
    """
    from app.services import player_search
    entry = player_search.get_directory(db).players.get(body.player_id)
    if entry is None:
        raise HTTPException(404, "Player not found")
    # A player has one gender; searching the other would only ever return nothing.
    row = db.execute(text("""
        SELECT lower(c.gender) FROM match_appearances a JOIN canonical_matches c ON c.id = a.canonical_match_id
        WHERE a.player_id = :p GROUP BY 1 ORDER BY count(*) DESC LIMIT 1"""), {"p": body.player_id}).first()
    gender = row[0] if row and row[0] in ("male", "female") else body.filters.gender
    f = body.filters.model_copy(update={"player_ids": [body.player_id], "gender": gender})
    aggregation, split_by = "combined", "venue_country"
    if body.view == "career":
        f = Filters(formats=f.formats, gender=f.gender, player_ids=[body.player_id])
    elif body.view in ("home", "away", "neutral"):
        f = f.model_copy(update={**{k: [] for k in _GEO_FIELDS if k != "opposition"}, "venue_relation": [body.view]})
    elif body.view == "country":
        aggregation = "split"
    elif body.view in _SPLIT_VIEWS:
        aggregation, split_by = "split", _SPLIT_VIEWS[body.view]
    out = {"player_id": body.player_id, "view": body.view, "filters": f.model_dump(mode="json"), "disciplines": {}}
    for d in body.disciplines:
        q = RecordQuery(metric=_PLAYER_METRIC[d], filters=f, aggregation=aggregation, split_by=split_by,
                        columns=_PLAYER_COLUMNS[d], use_default_qualification=False, limit=200)
        res = engine.run(db, q)
        if aggregation == "split":
            rows = [{**g["rows"][0], "group": g["group"]} for g in res["groups"] if g["rows"]]
            if body.view in ("year", "season", "format", "relation"):
                rows.sort(key=lambda r: str(r["group"]))
            else:   # grounds, tournaments, teams, countries, opponents: most-played first
                mkey = _PLAYER_COLUMNS[d][0]
                rows.sort(key=lambda r: (-((r.get("values") or {}).get(mkey) or 0), str(r["group"])))
        else:
            rows = res["rows"]
        out["disciplines"][d] = {"columns": res["columns"], "rows": rows, "notes": res["notes"],
                                 "coverage": res["coverage"]}
    out["player"] = {"id": entry.id, "name": entry.name, "full_name": entry.full_name, "nationality": entry.nationality,
                     "bowling_style": entry.bowling_style, "batting_style": entry.batting_style,
                     "image": entry.player_image, "gender": gender}
    return out


# ---------------------------------------------------------------- options

@router.get("/options")
def options(gender: str = Query("male", pattern="^(male|female)$"),
            formats: Optional[str] = Query(None, description="Comma-separated formats"),
            db: Session = Depends(get_db)):
    fmts = [f for f in (formats or "Test,ODI,T20I").split(",") if f in catalog.ALL_FORMATS] or ["Test"]
    classes = [c for f in fmts for c in engine.FORMAT_CLASSES[f]]
    p = {"g": gender, "fc": classes}
    countries = db.execute(text("""
        SELECT COALESCE(v.country, c.country) AS country, COUNT(*) AS n FROM canonical_matches c
        LEFT JOIN venues v ON v.id = c.venue_id
        WHERE c.gender = :g AND c.format_class = ANY(:fc) AND COALESCE(v.country, c.country) IS NOT NULL
        GROUP BY 1"""), p).all()
    merged = {}
    for name, n in countries:
        d = geography.display_country(name)
        merged[d] = merged.get(d, 0) + n
    teams = db.execute(text("""
        SELECT name, SUM(n) AS n, bool_or(intl) AS national FROM (
            SELECT team1_name AS name, COUNT(*) AS n, bool_or(format_class IN ('TEST','ODI','T20I')) AS intl
            FROM canonical_matches c WHERE c.gender = :g AND c.format_class = ANY(:fc) GROUP BY 1
            UNION ALL
            SELECT team2_name, COUNT(*), bool_or(format_class IN ('TEST','ODI','T20I'))
            FROM canonical_matches c WHERE c.gender = :g AND c.format_class = ANY(:fc) GROUP BY 1) t
        GROUP BY 1 ORDER BY 2 DESC"""), p).all()
    tournaments = db.execute(text("""
        SELECT t.id, t.name, COUNT(*) AS n, MIN(c.start_date) AS first, MAX(c.start_date) AS last
        FROM canonical_matches c JOIN tournaments t ON t.id = c.tournament_id
        WHERE c.gender = :g AND c.format_class = ANY(:fc) GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 400"""), p).all()
    span = db.execute(text("""SELECT MIN(start_date), MAX(start_date) FROM canonical_matches
        WHERE gender = :g AND format_class = ANY(:fc)"""), p).one()
    seasons = [s for (s,) in db.execute(text("""SELECT DISTINCT season FROM canonical_matches
        WHERE gender = :g AND format_class = ANY(:fc) AND season IS NOT NULL ORDER BY 1 DESC"""), p)]
    return {
        "formats": [{"id": f, "label": catalog.FORMAT_LABELS[f], "international": f in catalog.INTERNATIONAL_FORMATS}
                    for f in catalog.ALL_FORMATS],
        "countries": [{"name": k, "matches": v} for k, v in sorted(merged.items(), key=lambda kv: -kv[1])],
        "groups": [{"id": k, **v} for k, v in geography.GROUPS.items()],
        "relations": [{"id": "home", "label": "Home"}, {"id": "away", "label": "Away"},
                      {"id": "neutral", "label": "Neutral"}],
        "teams": [{"name": n, "matches": m, "national": bool(nat)} for n, m, nat in teams],
        "tournaments": [{"id": i, "name": n, "matches": m, "first": a, "last": b} for i, n, m, a, b in tournaments],
        "metrics": catalog.catalogue(),
        "default_columns": catalog.DEFAULT_COLUMNS,
        "all_columns": catalog.ALL_COLUMNS,
        "span": {"first": span[0], "last": span[1]},
        "seasons": seasons,
        "dismissal_types": [{"id": d, "label": d[0].upper() + d[1:] if d != "lbw" else "LBW"}
                            for d in ("caught", "bowled", "lbw", "run out", "stumped", "caught and bowled",
                                      "hit wicket", "other")],
        "split_options": [{"id": "venue_country", "label": "By host country"}, {"id": "opposition", "label": "By opposition"},
                          {"id": "year", "label": "By year"}, {"id": "season", "label": "By season"},
                          {"id": "tournament", "label": "By series"}, {"id": "ground", "label": "By ground"},
                          {"id": "venue_relation", "label": "Home / away / neutral"}, {"id": "team", "label": "By team"},
                          {"id": "format", "label": "By format"}],
        # Statsguru filters with no source data. Shown greyed out so it is clear why they cannot be used.
        "unsupported": [
            {"filter": "captaincy", "label": "Captaincy", "reason": "Cricsheet does not record who captained a side."},
            {"filter": "designated_keeper", "label": "Designated wicketkeeper",
             "reason": "Cricsheet does not mark the designated keeper. Role filters infer keepers from stumpings instead."},
            {"filter": "day_night", "label": "Day/night", "reason": "Cricsheet does not record whether a match was day/night."},
            {"filter": "batting_style", "label": "Type of batter (right/left hand)",
             "reason": "Batting hand is recorded for very few players, so this filter excludes almost everyone."},
            {"filter": "captains_involved", "label": "Match involving captains", "reason": "Captains are not recorded."},
            {"filter": "match_type", "label": "Match type (final, semi-final, group)",
             "reason": "Match stage is not stored yet."},
        ],
        "popular": interpreter.POPULAR,
    }
