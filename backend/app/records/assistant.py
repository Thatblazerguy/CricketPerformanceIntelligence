"""Records chatbot: ask anything, however vaguely; every number comes from the records engine.

Pipeline for one message:

1. The deterministic interpreter reads the message. If it understands all of it (and the message is
   not a follow-up such as "what about in England?"), that query is used as is.
2. Otherwise a small local model (Ollama, ``llama3.2:3b`` by default) rewrites the message, with the
   conversation so far, into ONE standalone question in the interpreter's vocabulary. The model's
   only job is language: it never sees or produces statistics.
3. The interpreter turns that question into a ``RecordQuery`` (chips the user can edit), the engine
   runs it, and the reply is written from the engine's rows by a template, so no figure in the
   answer can come from the model.

If Ollama is not running, step 2 is skipped and the bot says so; plain questions still work.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import List, Optional

import httpx
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.records import catalog, engine, interpreter
from app.records.query import RecordQuery

logger = logging.getLogger(__name__)

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
CHAT_MODEL = os.getenv("CPI_CHAT_MODEL", "llama3.2:3b")
TIMEOUT_S = float(os.getenv("CPI_CHAT_TIMEOUT", "60"))

_status_cache: dict = {"at": 0.0, "value": None}

FOLLOW_UP = re.compile(
    r"^\s*(what about|how about|and |now |only |just |same |also |instead|but |then |ok |okay |what if|in |for |"
    r"vs |versus |against |at home|away|overseas|since |before |after |by |with |without |minimum|min )"
    r"|\b(he|his|him|she|her|they|their|them|that|those|these|this one|same)\b", re.I)

SYSTEM_PROMPT = """You turn cricket questions into ONE clear search question for a cricket statistics database.
You never answer the question and never write numbers that are statistics. You only rewrite.

The search understands phrases like these (combine freely):
- statistics: runs, wickets, hundreds, fifties, double hundreds, ducks, sixes, fours, batting average,
  strike rate, bowling average, economy, bowling strike rate, five-wicket hauls, ten-wicket matches,
  maidens, catches, stumpings, dismissals, matches, highest individual scores, best bowling figures,
  best match figures, most runs in a match
- formats: Tests, ODIs, T20Is, IPL, BBL, PSL, The Hundred, T20 World Cup, ODI World Cup, the Ashes,
  Champions Trophy, Asia Cup, first-class, List A, franchise T20
- places: in <country>, in SENA, in the subcontinent, in Asia, in Africa, at home, away, overseas
- teams: by Indians / by Australians (players' country), against <country>, women
- conditions: batting first, chasing, after winning the toss, after losing the toss, as an opener,
  at number 3, middle order, lower order, dismissed lbw, on debut, in their last match, in wins,
  in losses, in draws, fourth innings, bilateral, by fast bowlers, by spinners, by wicketkeepers,
  by left-handers, active players
- time: since 2015, between 2010 and 2020, in 2023, in the 2000s, in the last 5 years
- qualification: minimum 20 innings, minimum 50 wickets, average above 50
- views: year by year, by country, by opposition, by ground, by series, innings by innings, match by match
- a player's name, e.g. "Virat Kohli Test runs in Australia"

Rules:
- Output a question that starts with a statistic or a player name. Prefer "Most ...", "Highest ...",
  "Best ...", "Lowest ..." or "<Player> <format> <statistic> ...".
- Keep EVERY condition in the message: player type (spinners, fast bowlers, openers, keepers),
  nationality, negations such as "non-Indian" or "foreign", places, years and formats. Never drop one.
- "non-Indian" / "foreign players in India" means "by non-Indians"; write it as "by non-Indian ...".
- "best batter" means most runs; "best bowler" means most wickets; "best finisher" means highest
  strike rate; "most consistent" means highest batting average; "most economical" means lowest economy.
- If no format is given, keep it out (the search picks Tests).
- For a follow-up, keep everything from the previous question and change only what the user changed.
- If the message is not about cricket statistics, set "question" to "" and put a short friendly reply
  asking for a cricket question in "clarify".
Reply with JSON only: {"question": "...", "clarify": null}"""

FEW_SHOT = [
    ("who's the best spinner in india?", None, "Most Test wickets by spinners in India"),
    ("which batter tore into the aussies in their own backyard", None, "Most Test runs in Australia against Australia"),
    ("how good was kohli down under", None, "Virat Kohli Test runs in Australia"),
    ("best finisher in the ipl", None, "Highest strike rate in the IPL"),
    ("best overseas spinner to play in india", None, "Most Test wickets by non-Indian spinners in India"),
    ("which foreign batter did well in england in odis", None, "Most ODI runs by non-English batters in England"),
    ("what about england?", "Most Test wickets by spinners in India", "Most Test wickets by spinners in England"),
    ("only since 2015", "Most ODI runs by Indians in Australia", "Most ODI runs by Indians in Australia since 2015"),
    ("show me all of rohit's odi knocks", None, "Rohit Sharma ODI innings by innings"),
    ("who's the greatest test opener", None, "Most Test runs as an opener"),
    ("who chases best in odis", None, "Highest ODI batting average chasing minimum 20 innings"),
    ("what's the weather like", None, ""),
]


# ============================================================================ Ollama

def status(force: bool = False) -> dict:
    """Is the local model reachable and installed? Cached for 30 s."""
    now = time.time()
    if not force and _status_cache["value"] is not None and now - _status_cache["at"] < 30:
        return _status_cache["value"]
    value = {"available": False, "model": CHAT_MODEL, "host": OLLAMA_HOST, "installed": [], "reason": None}
    try:
        r = httpx.get(f"{OLLAMA_HOST}/api/tags", timeout=1.5)
        r.raise_for_status()
        names = [m.get("name") for m in r.json().get("models", [])]
        value["installed"] = names
        if CHAT_MODEL in names or f"{CHAT_MODEL}:latest" in names:
            value["available"] = True
        else:
            value["reason"] = f"Model {CHAT_MODEL} is not installed. Run: ollama pull {CHAT_MODEL}"
    except Exception:  # noqa: BLE001 - any failure means "not reachable"
        value["reason"] = f"Ollama is not running at {OLLAMA_HOST}. Start it with: ollama serve"
    _status_cache.update(at=now, value=value)
    return value


def _rewrite(message: str, previous_question: Optional[str]) -> Optional[dict]:
    """Ask the local model for one standalone search question. Returns {"question", "clarify"} or None."""
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for user, prev, out in FEW_SHOT:
        content = f"Previous question: {prev}\nMessage: {user}" if prev else f"Message: {user}"
        reply = {"question": out, "clarify": None if out else "I can help with cricket records. Try asking about a player, a team or a statistic."}
        messages += [{"role": "user", "content": content}, {"role": "assistant", "content": json.dumps(reply)}]
    content = f"Previous question: {previous_question}\nMessage: {message}" if previous_question else f"Message: {message}"
    messages.append({"role": "user", "content": content})
    body = {
        "model": CHAT_MODEL, "messages": messages, "stream": False, "keep_alive": "15m",
        "format": {"type": "object", "properties": {"question": {"type": "string"},
                                                    "clarify": {"type": ["string", "null"]}},
                   "required": ["question", "clarify"]},
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 120},
    }
    try:
        r = httpx.post(f"{OLLAMA_HOST}/api/chat", json=body, timeout=TIMEOUT_S)
        r.raise_for_status()
        out = json.loads(r.json()["message"]["content"])
        q = str(out.get("question") or "").strip()[:300]
        clarify = out.get("clarify")
        return {"question": q, "clarify": str(clarify).strip()[:300] if clarify else None}
    except Exception as exc:  # noqa: BLE001
        logger.warning("records chat rewrite failed: %s", exc)
        _status_cache["value"] = None
        return None


# ============================================================================ pipeline

def _confident(parsed: dict) -> bool:
    return bool(parsed.get("ok")) and not parsed.get("ignored")


# Filters the interpreter found in the user's own words are kept if the model's rephrasing drops them
# (small models sometimes lose "spinners" or "non-Indian"). Chip fields that cover several filter keys:
_CHIP_FIELDS = {"dates": ("date_from", "date_to"), "batting_position": ("batting_position_from", "batting_position_to")}
_CARRY = ("nationality", "exclude_nationality", "teams", "opposition", "venue_countries", "venue_groups", "venue_relation",
          "tournament_ids", "innings_numbers", "results", "roles", "bowling_types", "batting_hands", "status", "toss",
          "bat_first", "seasons", "tournament_sizes", "career_match", "batting_position_from", "batting_position_to",
          "runs_from", "runs_to", "dismissed", "dismissal_types", "date_from", "date_to", "player_ids",
          "age_from", "age_to")


def _carry_over(direct: dict, candidate: dict) -> List[str]:
    """Copy conditions understood in the original message that the rewritten question lost."""
    src = (direct.get("query") or {}).get("filters") or direct.get("partial_filters")
    if not src or not candidate.get("ok"):
        return []
    dst = candidate["query"]["filters"]
    carried = [k for k in _CARRY if src.get(k) not in (None, [], "") and dst.get(k) in (None, [], "")]
    if dst.get("exclude_nationality") and "venue_relation" in carried:
        carried.remove("venue_relation")      # "foreign players in India" already says it; don't add a second rule
    if src.get("gender") == "female" and dst.get("gender") != "female":
        carried.append("gender")
    if not carried:
        return []
    for k in carried:
        dst[k] = src[k]
    try:
        candidate["query"] = RecordQuery.model_validate(candidate["query"]).model_dump(mode="json")
    except ValidationError:
        return []
    labels = []
    for chip in direct.get("chips", []):
        keys = _CHIP_FIELDS.get(chip["field"], (chip["field"],))
        if any(k in carried for k in keys) and chip.get("source") != "default":
            candidate["chips"].append(chip)
            labels.append(f"{chip['label']}: {chip['value']}")
    return labels


def _previous_question(history: List[dict]) -> Optional[str]:
    for h in reversed(history or []):
        if h.get("role") == "assistant" and h.get("question"):
            return h["question"]
    return None


def chat(db: Session, message: str, history: Optional[List[dict]] = None) -> dict:
    message = (message or "").strip()
    previous = _previous_question(history or [])
    llm = status()
    direct = interpreter.interpret(db, message)
    follow_up = bool(previous) and bool(FOLLOW_UP.search(message))

    used_question, source, parsed, rewrite = message, "rules", direct, None
    if not _confident(direct) or follow_up:
        if llm["available"]:
            rewrite = _rewrite(message, previous if follow_up or not direct.get("ok") else None)
        if rewrite and rewrite["question"]:
            candidate = interpreter.interpret(db, rewrite["question"])
            if candidate.get("ok") and (not direct.get("ok") or follow_up
                                        or len(candidate.get("ignored", [])) <= len(direct.get("ignored", []))):
                kept = [] if follow_up else _carry_over(direct, candidate)
                used_question, source, parsed = rewrite["question"], "model", candidate
                if kept:
                    parsed.setdefault("warnings", []).append("Kept from your message: " + "; ".join(kept) + ".")
        elif rewrite and rewrite["clarify"] and not direct.get("ok"):
            return _reply(message, rewrite["clarify"], source="model", llm=llm)

    if not parsed.get("ok"):
        text = parsed.get("error") or "I couldn't turn that into a search."
        if parsed.get("hint"):
            text += " " + parsed["hint"]
        if not llm["available"]:
            text += f" (The local language model is offline, so only clearly worded questions work right now. {llm['reason']})"
        return _reply(message, text, interpretation=parsed, source=source, llm=llm)

    try:
        q = RecordQuery.model_validate(parsed["query"])
        result = engine.run(db, q)
    except (ValidationError, ValueError) as exc:
        return _reply(message, f"That search could not run: {exc}", interpretation=parsed, source=source, llm=llm)
    return _reply(message, summarise(result, parsed), question=used_question, interpretation=parsed,
                  result=result, source=source, llm=llm,
                  note=None if source == "rules" or used_question == message else f"Searched for: “{used_question}”")


def _reply(message, text, *, question=None, interpretation=None, result=None, source="rules", llm=None, note=None):
    return {"message": message, "answer": text, "question": question, "note": note, "source": source,
            "interpretation": interpretation, "result": result,
            "model": (llm or {}).get("model"), "llm_available": bool((llm or {}).get("available"))}


# ============================================================================ answer text (template only)

def _fmt(v, fmt: Optional[str] = None) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.1f}%" if fmt == "pct" else f"{v:.2f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


_SCOPE_WORDS = {
    "venue_countries": "in {}", "venue_groups": "in {}", "nationality": "by players from {}",
    "exclude_nationality": "by players not from {}", "opposition": "against {}", "teams": "for {}",
    "bowling_types": "{} bowlers", "dates": "{}", "tournament_ids": "{}", "gender": "{}",
}


def _scope(parsed: dict) -> str:
    """Readable scope ("Test, spin bowlers, in India, by players not from India") from the chips."""
    skip = {"metric", "sort_dir", "player_ids", "view"}
    parts = []
    for c in parsed.get("chips", []):
        if c["field"] in skip or c["field"].startswith("qualification"):
            continue
        if c["field"] == "gender" and c["value"] == "Men":
            continue
        value = c["value"].lower() if c["field"] == "bowling_types" else c["value"]
        parts.append(_SCOPE_WORDS.get(c["field"], "{}").format(value))
    return ", ".join(dict.fromkeys(parts))


def summarise(result: dict, parsed: dict) -> str:
    m = result["metric"]
    label, fmt = m["label"], m.get("format")
    scope = _scope(parsed)
    scope_txt = f" ({scope})" if scope else ""
    one_player = len(parsed["query"]["filters"].get("player_ids") or []) == 1
    incomplete = " Some figures are incomplete in the source (marked †)."

    if result["kind"] in ("innings", "match"):
        rows = result.get("rows") or []
        if not rows:
            return f"No innings match that search{scope_txt}."
        if result.get("order_by") == "date":
            name = rows[0]["player"]["name"]
            return (f"{name}: {result['total']:,} {'innings' if result['kind'] == 'innings' else 'matches'} found{scope_txt}, "
                    f"listed {'oldest' if result.get('sort_dir') == 'asc' else 'newest'} first.")
        top = rows[0]
        mt = top["match"]
        others = ", ".join(f"{r['player']['name']} {r['metric_value']}" for r in rows[1:4])
        where = " ".join(x for x in [f"against {mt['opposition']}" if mt.get("opposition") else "",
                                      f"at {mt['venue']}" if mt.get("venue") else "",
                                      f"on {mt['date']}" if mt.get("date") else ""] if x)
        return f"{label}{scope_txt}: {top['player']['name']} {top['metric_value']} {where}." + (f" Next: {others}." if others else "")

    if result.get("groups") is not None:          # split
        groups = [g for g in result["groups"] if g["rows"]]
        if not groups:
            return f"Nothing matches that search{scope_txt}."
        if one_player:
            name = groups[0]["rows"][0]["player"]["name"]
            numeric = [(g["group"], g["rows"][0]["metric_value"]) for g in groups
                       if isinstance(g["rows"][0]["metric_value"], (int, float))]
            if numeric:
                best = (max if m["higher_is_better"] else min)(numeric, key=lambda x: x[1])
                return (f"{name}, {label.lower()} split {len(groups)} ways{scope_txt}. "
                        f"Best: {best[0]} with {_fmt(best[1], fmt)}.")
            return f"{name}, {label.lower()} split {len(groups)} ways{scope_txt}."
        leaders = "; ".join(f"{g['group']}: {g['rows'][0]['player']['name']} {_fmt(g['rows'][0]['metric_value'], fmt)}"
                            for g in groups[:4])
        return f"{label} leaders by group{scope_txt}: {leaders}" + ("…" if len(groups) > 4 else ".")

    rows = result.get("rows") or []
    if not rows:
        extra = ""
        if result.get("excluded_by_qualification"):
            extra = f" {result['excluded_by_qualification']} players were left out by the minimum qualification."
        return f"No players match that search{scope_txt}.{extra}"
    if one_player:
        r = rows[0]
        v = r["values"]
        bits = []
        for key in ("matches", "bowl_matches", "field_matches"):
            if v.get(key) is not None:
                bits.append(f"{_fmt(v[key])} matches")
                break
        main = f"{_fmt(r['metric_value'], fmt)} {label.lower()}"
        for key, word in (("runs", "runs"), ("batting_average", "average"), ("strike_rate", "strike rate"),
                          ("hundreds", "hundreds"), ("wickets", "wickets"), ("bowling_average", "average"),
                          ("economy", "economy"), ("five_wickets", "five-fors"), ("catches", "catches")):
            if key != m["key"] and v.get(key) is not None and len(bits) < 4:
                bits.append(f"{_fmt(v[key])} {word}")
        text = f"{r['player']['name']}{scope_txt}: {main}" + (f" ({', '.join(bits)})" if bits else "") + "."
        if r["status"].get(m["key"]) not in (None, "verified"):
            text += incomplete
        return text
    top = rows[0]
    tie = " (tied)" if top.get("tied") else ""
    verb = "lowest" if result.get("sort_dir") == "asc" else "highest"
    if m["kind"] == "count" and result.get("sort_dir") != "asc":
        lead = f"{top['player']['name']} has the most {label.lower()}{scope_txt}: {_fmt(top['metric_value'], fmt)}{tie}."
    else:
        lead = f"{top['player']['name']} has the {verb} {label.lower()}{scope_txt}: {_fmt(top['metric_value'], fmt)}{tie}."
    others = ", ".join(f"{r['player']['name']} {_fmt(r['metric_value'], fmt)}" for r in rows[1:4])
    text = lead + (f" Next: {others}." if others else "")
    if result.get("qualification"):
        q = ", ".join(f"{v} {k.replace('min_', '')}" for k, v in result["qualification"].items())
        text += f" Minimum {q}."
    if top["status"].get(m["key"]) not in (None, "verified"):
        text += incomplete
    return text
