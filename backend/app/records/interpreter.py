"""Deterministic natural-language interpreter for records questions.

Turns a question such as "Most hundreds by Indians in SENA Tests" into a
``RecordQuery`` plus a list of human-readable interpretation chips. It is a
rule-based parser: no statistics are produced here and no language model is
involved, so the same question always yields the same query. Every part it
recognises is reported (so the UI can show and edit it), every word it could
not use is listed, and a question without a recognisable statistic or player
returns an explanatory error instead of a guess.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.records import catalog, geography
from app.records.query import Condition, Filters, Qualification, RecordQuery
from app.services import player_search

# --------------------------------------------------------------------------- vocabulary

COUNTRIES = [
    "South Africa", "England", "New Zealand", "Australia", "India", "Pakistan", "Sri Lanka", "Bangladesh",
    "West Indies", "Zimbabwe", "Afghanistan", "Ireland", "Scotland", "Netherlands", "United Arab Emirates",
    "Nepal", "Oman", "Namibia", "Kenya", "Canada", "United States of America", "Hong Kong", "Papua New Guinea",
    "Wales", "Malaysia", "Singapore", "Uganda",
]
COUNTRY_ALIASES = {
    "uae": "United Arab Emirates", "usa": "United States of America",
    "united states": "United States of America", "america": "United States of America", "nz": "New Zealand",
    "sa": "South Africa", "rsa": "South Africa", "aus": "Australia", "eng": "England", "ind": "India",
    "pak": "Pakistan", "sl": "Sri Lanka", "ban": "Bangladesh", "wi": "West Indies", "windies": "West Indies",
    "caribbean": "West Indies", "zim": "Zimbabwe", "afg": "Afghanistan", "png": "Papua New Guinea",
    "holland": "Netherlands", "uk": "England",
}
DEMONYMS = {
    "indian": "India", "indians": "India", "australian": "Australia", "australians": "Australia", "aussie": "Australia",
    "aussies": "Australia", "english": "England", "englishman": "England", "englishmen": "England",
    "south african": "South Africa", "south africans": "South Africa", "proteas": "South Africa",
    "new zealander": "New Zealand", "new zealanders": "New Zealand", "kiwi": "New Zealand", "kiwis": "New Zealand",
    "pakistani": "Pakistan", "pakistanis": "Pakistan", "sri lankan": "Sri Lanka", "sri lankans": "Sri Lanka",
    "west indian": "West Indies", "west indians": "West Indies", "bangladeshi": "Bangladesh",
    "bangladeshis": "Bangladesh", "zimbabwean": "Zimbabwe", "zimbabweans": "Zimbabwe", "afghan": "Afghanistan",
    "afghans": "Afghanistan", "irish": "Ireland", "scottish": "Scotland", "scots": "Scotland", "dutch": "Netherlands",
    "nepali": "Nepal", "nepalese": "Nepal", "namibian": "Namibia", "namibians": "Namibia",
}
GROUP_WORDS = {
    "sena": "SENA", "sena countries": "SENA", "subcontinent": "SUBCONTINENT", "the subcontinent": "SUBCONTINENT",
    "subcontinental": "SUBCONTINENT", "asia": "ASIA", "asian": "ASIA", "africa": "AFRICA", "african": "AFRICA",
}
# Known competitions -> (formats, anchored tournament-name pattern, label)
COMPETITIONS = [
    (r"\b(ipl|indian premier league)\b", ["T20"], r"^Indian Premier League$", "Indian Premier League"),
    (r"\b(bbl|big bash( league)?)\b", ["T20"], r"^Big Bash League$", "Big Bash League"),
    (r"\b(psl|pakistan super league)\b", ["T20"], r"^Pakistan Super League$", "Pakistan Super League"),
    (r"\b(cpl|caribbean premier league)\b", ["T20"], r"^Caribbean Premier League$", "Caribbean Premier League"),
    (r"\b(bpl|bangladesh premier league)\b", ["T20"], r"^Bangladesh Premier League$", "Bangladesh Premier League"),
    (r"\bthe hundred\b", ["T20"], r"^The Hundred (Men's|Women's) Competition$", "The Hundred"),
    (r"\b(t20 world cups?|world t20s?|world twenty20s?|t20 wc)\b", ["T20I"],
     r"^(ICC )?(Men's |Women's )?(T20 World Cup|World Twenty20)$", "T20 World Cup"),
    (r"\b(odi world cups?|cricket world cups?|world cups?|50 over world cups?)\b", ["ODI"],
     r"^(ICC )?(Men's |Women's )?(Cricket )?World Cup$", "ODI World Cup"),
    (r"\bchampions trophy\b", ["ODI"], r"^ICC Champions Trophy$", "ICC Champions Trophy"),
    (r"\basia cups?\b", None, r"^(Men's |Women's )?Asia Cup$", "Asia Cup"),
    (r"\b(the )?ashes\b", ["Test"], r"^The Ashes$", "The Ashes"),
    (r"\bborder[ -]gavaskar( trophy)?\b", ["Test"], r"^Border-Gavaskar Trophy$", "Border-Gavaskar Trophy"),
]

FORMAT_PATTERNS = [
    (r"\b(t20is?|t20 internationals?|twenty20 internationals?|t20 international cricket)\b", ["T20I"]),
    (r"\b(odis?|one ?day internationals?|odi cricket)\b", ["ODI"]),
    (r"\b(tests?|test cricket|test matches|test match)\b", ["Test"]),
    (r"\b(first ?class|multi ?day domestic|mdm)\b", ["MDM"]),
    (r"\b(list a|one ?day domestic|odm)\b", ["ODM"]),
    (r"\b(franchise( t20)?|domestic t20s?|t20 leagues?)\b", ["T20"]),
    (r"\b(t20s|t20 cricket|t20|twenty20)\b", ["T20I", "T20"]),
]

# (pattern, metric, discipline-context) in priority order: longer phrases first.
METRIC_PATTERNS: List[Tuple[str, str]] = [
    (r"\bbest (bowling )?(match figures|figures in a match|bowling in a match)\b", "match_figures"),
    (r"\bbest (bowling )?figures\b|\bbest bowling(?! (strike|average|economy|averages|strike rates?))( in an innings)?\b|\bbest innings figures\b", "innings_figures"),
    (r"\b(highest|best|biggest|top) (individual )?(scores?|innings|knocks)\b|\bhighest individual scores?\b", "innings_score"),
    (r"\b(double (centuries|century|hundreds|hundred|tons|ton)|200s)\b", "double_hundreds"),
    (r"\b(triple (centuries|century|hundreds|hundred|tons|ton)|300s)\b", "triple_hundreds"),
    (r"\b(10|ten)[ -]?(wicket|wkt)s?( match)?( hauls?)?( in a match)?\b|\b10wm\b", "ten_wickets"),
    (r"\b(5|five)[ -]?(wicket|wkt)s?( hauls?)?( in an innings)?\b|\bfive[ -]?fors?\b|\bfifers?\b|\bfivefers?\b|\b5wi\b", "five_wickets"),
    (r"\b(4|four)[ -]?(wicket|wkt)s?( hauls?)?\b", "four_wickets"),
    (r"\b(50 plus|50\+|fifty plus) scores\b|\bfifty plus\b", "fifty_plus"),
    (r"\b(centuries|century|hundreds|tons|100s)\b", "hundreds"),
    (r"\b(fifties|half centuries|half century|50s)\b", "fifties"),
    (r"\bducks?\b", "ducks"),
    (r"\b(sixes|6s)\b", "sixes"),
    (r"\b(fours|4s)\b", "fours"),
    (r"\bboundary (percentage|%|pct)\b", "boundary_pct"),
    (r"\bdot[ -]?ball (percentage|%|pct)\b|\bdot balls?\b|\bdot %\b", "dot_pct"),
    (r"\beconomy( rates?)?\b|\beconomical\b", "economy"),
    (r"\bbowling strike rates?\b", "bowling_strike_rate"),
    (r"\bbowling averages?\b", "bowling_average"),
    (r"\bbatting averages?\b", "batting_average"),
    (r"\bbatting strike rates?\b", "strike_rate"),
    (r"\bstrike rates?\b|\bsr\b", "strike_rate"),
    (r"\baverages?\b", "batting_average"),
    (r"\bmaidens?\b", "maidens"),
    (r"\bruns conceded\b", "runs_conceded"),
    (r"\bballs faced\b", "balls"),
    (r"\bwicket ?keeping dismissals\b|\bdismissals\b", "dismissals"),
    (r"\bcatches\b", "catches"),
    (r"\bstumpings\b", "stumpings"),
    (r"\brun ?outs\b", "run_outs"),
    (r"\b(wickets|wkts|scalps)\b", "wickets"),
    (r"\bruns\b", "runs"),
]
BOWLING_CONTEXT = re.compile(r"\b(bowl\w*|wickets?|economy|spinners?|pacers?|seamers?|quicks?|fast bowlers?|pace bowlers?|spin bowlers?)\b")
FIELDING_CONTEXT = re.compile(r"\b(field\w*|catch\w*|keep\w*)\b")
STOPWORDS = set("""a an the by of in at for with and or to from on who which what is are was were has have had
    players player cricketers cricketer batters batter batsmen batsman stats statistics record records list show me
    find get give all time ever career careers scored score made taken took take hit his her their
    countries country conditions venues venue grounds ground matches match cricket number total overall
    please top most highest best greatest leading lowest fewest least worst any as than during between
    since until till before after over under above below more less side sides team teams i s
    batting bowling fielding stats figures numbers performance performances do does did how many
    play played playing plays good great""".split())


@dataclass
class Chip:
    field: str
    label: str
    value: str
    source: str = "query"     # query | default


@dataclass
class _State:
    text: str
    used: List[Tuple[int, int]] = field(default_factory=list)

    def free(self, a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in self.used)

    def take(self, pattern: str, flags=0):
        """First unconsumed match of ``pattern``; marks it consumed."""
        for m in re.finditer(pattern, self.text, flags):
            if self.free(m.start(), m.end()):
                self.used.append((m.start(), m.end()))
                return m
        return None

    def take_gapped(self, pattern: str):
        """Like ``take`` but words already consumed (e.g. "Test" in "highest Test score") may sit inside
        the phrase: consumed text is blanked out and spaces in the pattern match any run of whitespace."""
        masked = list(self.text)
        for a, b in self.used:
            masked[a:b] = " " * (b - a)
        masked = "".join(masked)
        rx = re.sub(r"(?<!\\) (?![^\[]*\])", r"\\s+", pattern)     # spaces outside [...] -> \s+
        for m in re.finditer(rx, masked):
            if masked[m.start()] != " ":
                self.used.append((m.start(), m.end()))
                return m
        return None

    def take_all(self, pattern: str):
        out = []
        while True:
            m = self.take(pattern)
            if not m:
                return out
            out.append(m)

    def leftover(self) -> List[Tuple[int, str]]:
        words = []
        for m in re.finditer(r"[a-z0-9][a-z0-9.]*", self.text):
            if self.free(m.start(), m.end()):
                words.append((m.start(), m.group()))
        return words


def _normalise(q: str) -> str:
    s = q.lower().replace("’", "'")
    s = re.sub(r"'s\b", "", s)
    s = s.replace("'", "").replace("–", "-").replace("—", "-")
    s = re.sub(r"[?!;:()\"]", " ", s)
    s = s.replace(",", " , ")
    s = re.sub(r"(?<=\d)-(?=\d)", " to ", s)      # 2010-2020
    return " ".join(s.split())


def _country_regex() -> str:
    names = sorted({c.lower() for c in COUNTRIES} | set(COUNTRY_ALIASES), key=len, reverse=True)
    return "(" + "|".join(re.escape(n) for n in names) + ")"


def _resolve_country(token: str) -> Optional[str]:
    t = token.strip().lower()
    if t in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[t]
    for c in COUNTRIES:
        if c.lower() == t:
            return "England" if c == "Wales" else c
    return None


# --------------------------------------------------------------------------- interpreter

def interpret(db: Optional[Session], question: str, today: Optional[date] = None) -> dict:
    today = today or date.today()
    raw = (question or "").strip()
    if not raw:
        return _error("Type a cricket records question, for example “Most Test hundreds by Indians in SENA”.")
    st = _State(_normalise(raw))
    chips: List[Chip] = []
    warnings: List[str] = []
    f = Filters()
    formats: List[str] = []
    qual = Qualification()
    conditions: List[Condition] = []
    explicit_dir: Optional[str] = None
    C = _country_regex()

    # ---- gender
    if st.take(r"\b(women|womens|women s|female|ladies)\b"):
        f.gender = "female"
        chips.append(Chip("gender", "Gender", "Women"))
    st.take(r"\b(men|mens|male)\b")

    # ---- competitions (before formats: "T20 World Cup" is a competition)
    tournament_ids, tournament_labels = [], []
    for pattern, fmts, name_re, label in COMPETITIONS:
        if st.take(pattern):
            if db is not None:
                ids = [r for (r,) in db.execute(text("SELECT id FROM tournaments WHERE name ~* :re"), {"re": name_re})]
                tournament_ids.extend(ids)
                if not ids:
                    warnings.append(f"No {label} matches are in the data.")
            tournament_labels.append(label)
            if fmts:
                formats.extend(x for x in fmts if x not in formats)
    if tournament_labels:
        f.tournament_ids = tournament_ids
        chips.append(Chip("tournament_ids", "Competition", ", ".join(tournament_labels)))

    # ---- formats
    for pattern, fmts in FORMAT_PATTERNS:
        if st.take_all(pattern):
            formats.extend(x for x in fmts if x not in formats)
    if "T20" in formats and "T20I" in formats and not tournament_labels:
        warnings.append("“T20” was read as all T20 cricket (internationals and franchise). Choose T20I or T20 to narrow it.")

    # ---- innings number / chasing (before metrics: "fourth-innings" contains "innings")
    inn_words = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "last": 4}
    for m in st.take_all(r"\b(first|1st|second|2nd|third|3rd|fourth|4th|last)[ -]innings\b"):
        n = inn_words[m.group(1)]
        if n not in f.innings_numbers:
            f.innings_numbers.append(n)
    if f.innings_numbers:
        chips.append(Chip("innings_numbers", "Innings", ", ".join(_ordinal(n) for n in f.innings_numbers)))

    # ---- batting order and toss (relative to the player's side)
    if st.take(r"\b(while chasing|when chasing|in chases|in run chases|chasing|run chases|fielding first|bowling first|batting second)\b"):
        f.bat_first = "fielding_first"
        chips.append(Chip("bat_first", "Batting order", "Fielding first (chasing)"))
    elif st.take(r"\b(batting first|setting (a )?targets?|defending|bowling second|fielding second)\b"):
        f.bat_first = "batting_first"
        chips.append(Chip("bat_first", "Batting order", "Batting first"))
    if st.take(r"\b(after |when |having )?(winning|won|wins) the toss\b"):
        f.toss = "won"
        chips.append(Chip("toss", "Toss", "Won the toss"))
    elif st.take(r"\b(after |when |having )?(losing|lost|loses) the toss\b"):
        f.toss = "lost"
        chips.append(Chip("toss", "Toss", "Lost the toss"))

    # ---- batting position
    pos_words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                 "ten": 10, "eleven": 11}
    pos = None
    if m := st.take(r"\b(?:batting |bats )?(?:at|as)\s+(?:number|no|#)\s*(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven)\b"):
        n = pos_words.get(m.group(1)) or int(m.group(1))
        if 1 <= n <= 11:
            pos = (n, n, f"Number {n}")
    elif st.take(r"\b(as (an )?)?(openers?|opening (batters?|batsmen|batsman|pair)|opening)\b"):
        pos = (1, 2, "Openers (1–2)")
    elif st.take(r"\btop[ -]order\b"):
        pos = (1, 3, "Top order (1–3)")
    elif st.take(r"\bmiddle[ -]order\b"):
        pos = (4, 7, "Middle order (4–7)")
    elif st.take(r"\b(lower[ -]order|tail[ -]?enders?|tail)\b"):
        pos = (8, 11, "Lower order (8–11)")
    if pos:
        f.batting_position_from, f.batting_position_to = pos[0], pos[1]
        chips.append(Chip("batting_position", "Batting position", pos[2]))

    # ---- dismissal ("most times dismissed lbw")
    dismissal_metric = False
    if m := st.take(r"\b(?:times\s+)?(?:dismissed|out|getting out|got out)\s+(caught and bowled|caught|bowled|lbw|stumped|run out|hit wicket)\b"):
        f.dismissal_types = [m.group(1)]
        chips.append(Chip("dismissal_types", "Dismissal", m.group(1)))
        dismissal_metric = True
    elif st.take(r"\b(unbeaten|not out)\s+(innings|knocks|scores)\b"):
        f.dismissed = "not_out"
        chips.append(Chip("dismissed", "Dismissed", "Not out"))

    # ---- first / last match of a career
    if st.take(r"\b(?:on|in)\s+(?:their |his |her )?(?:test |odi |t20i )?debuts?(?: matches| match)?\b|\bdebutants?\b") or st.take(r"\bdebuts?\b"):
        f.career_match = ["debut"]
        chips.append(Chip("career_match", "Career", "Debut match"))
    elif st.take(r"\b(?:in )?(?:their |his |her )?(?:last|final|farewell) (?:test |odi |t20i )?(?:match|matches|game|appearance)\b"):
        f.career_match = ["last"]
        chips.append(Chip("career_match", "Career", "Last match"))

    # ---- series / tournament size
    if st.take(r"\bbilateral( series| matches| cricket)?\b"):
        f.tournament_sizes = ["two"]
        chips.append(Chip("tournament_sizes", "Series type", "Two-team series"))
    elif st.take(r"\b(tri[ -]?series|triangular( series)?|tri[ -]nation( series)?)\b"):
        f.tournament_sizes = ["three_four"]
        chips.append(Chip("tournament_sizes", "Series type", "3–4 team series"))
    elif st.take(r"\b(icc (events|tournaments)|multi[ -]team tournaments?)\b"):
        f.tournament_sizes = ["five_plus"]
        chips.append(Chip("tournament_sizes", "Series type", "5+ team tournaments"))

    # ---- view: splits and lists
    view = None
    for pattern, kind in ((r"\b(innings by innings|every innings|each innings|all (his |her |their )?innings|innings list|list of innings)\b", "innings"),
                          (r"\b(match by match|every match|each match|match totals)\b", "match"),
                          (r"\b(year by year|by year|each year|per year|every year|yearly|year[ -]wise)\b", "year"),
                          (r"\b(season by season|by season|each season|per season|every season|season[ -]wise)\b", "season"),
                          (r"\b(country by country|by country|each country|per country|country[ -]wise|by host country)\b", "venue_country"),
                          (r"\b(by opposition|against each (team|side|opponent)|opposition[ -]wise|by opponent)\b", "opposition"),
                          (r"\b(by ground|ground by ground|each ground|by venue|venue by venue|each venue|ground[ -]wise)\b", "ground"),
                          (r"\b(by series|series by series|each series|per series|series[ -]wise)\b", "tournament")):
        if st.take(pattern):
            view = kind
            break

    # ---- years
    _parse_years(st, f, chips, today)

    # ---- qualification ("minimum 20 innings")
    for m in st.take_all(r"\b(?:min(?:imum)?|at least)\s+(\d+)\s+(innings|matches|tests|wickets|runs|balls)\b"):
        n, unit = int(m.group(1)), m.group(2)
        key = {"innings": "min_innings", "matches": "min_matches", "tests": "min_matches", "wickets": "min_wickets",
               "runs": "min_runs", "balls": "min_balls"}[unit]
        setattr(qual, key, n)
        chips.append(Chip(f"qualification.{key}", "Minimum", f"{n} {unit}"))

    # ---- conditions ("average above 50")
    cond_metrics = {"average": None, "batting average": "batting_average", "bowling average": "bowling_average",
                    "strike rate": None, "economy": "economy", "runs": "runs", "wickets": "wickets"}
    for m in st.take_all(r"\b(batting average|bowling average|average|strike rate|economy)\s+(?:of\s+)?"
                         r"(above|over|greater than|more than|at least|below|under|less than|at most|>=|<=|>|<)\s+(\d+(?:\.\d+)?)\b"):
        name, op_word, value = m.group(1), m.group(2), float(m.group(3))
        op = {"above": ">", "over": ">", "greater than": ">", "more than": ">", "at least": ">=", ">=": ">=", ">": ">",
              "below": "<", "under": "<", "less than": "<", "at most": "<=", "<=": "<=", "<": "<"}[op_word]
        key = cond_metrics[name]
        if key is None:
            bowling = bool(BOWLING_CONTEXT.search(st.text))
            key = ("bowling_average" if name == "average" else "bowling_strike_rate") if bowling else \
                  ("batting_average" if name == "average" else "strike_rate")
        conditions.append(Condition(metric=key, op=op, value=value))
        chips.append(Chip("conditions", "Condition", f"{catalog.METRICS[key].label} {op} {value:g}"))

    # ---- a bare year ("IPL 2023", "the 2019 World Cup") when no range was given
    if f.date_from is None and f.date_to is None:
        if m := st.take(r"\b((?:19|20)\d{2})(?:/\d{2})?\b(?!\s*(?:runs|balls|wickets|innings|matches))"):
            yr = int(m.group(1))
            if 1877 <= yr <= today.year + 1:
                f.date_from, f.date_to = date(yr, 1, 1), date(yr, 12, 31)
                chips.append(Chip("dates", "Years", str(yr)))

    # ---- metric
    metric_key = None
    for pattern, key in METRIC_PATTERNS:
        if st.take(pattern) or st.take_gapped(pattern):
            metric_key = key
            break
    bowling_ctx = bool(BOWLING_CONTEXT.search(st.text))
    if metric_key in ("strike_rate", "batting_average") and bowling_ctx and not re.search(r"\bbatting\b", st.text):
        metric_key = "bowling_strike_rate" if metric_key == "strike_rate" else "bowling_average"
    if metric_key == "runs" and bowling_ctx and re.search(r"\bconced", st.text):
        metric_key = "runs_conceded"
    if metric_key is None and conditions:
        metric_key = conditions[0].metric
    if metric_key is None and dismissal_metric:
        metric_key = "innings"
    if metric_key is None and re.search(r"\b(most|highest|top)\b", st.text) and re.search(r"\b(innings|matches|appearances|caps)\b", st.text):
        metric_key = "innings" if st.take(r"\binnings\b") else "matches"
        st.take(r"\b(matches|appearances|caps)\b")

    # ---- direction words
    if st.take(r"\b(lowest|fewest|least)\b"):
        explicit_dir = "asc"
    elif st.take(r"\bworst\b"):
        explicit_dir = "worst"
    st.take_all(r"\b(most|highest|best|top|greatest|leading)\b")

    # ---- player type words
    if st.take(r"\b(fast bowlers?|pace bowlers?|pacers?|pacemen|seamers?|seam bowlers?|quicks?|fast|pace|seam)\b"):
        f.bowling_types = ["pace"]
        chips.append(Chip("bowling_types", "Bowling type", "Pace"))
    elif st.take(r"\b(spinners?|spin bowlers?|slow bowlers?|spin)\b"):
        f.bowling_types = ["spin"]
        chips.append(Chip("bowling_types", "Bowling type", "Spin"))
    if st.take(r"\b(wicket ?keepers?|keepers?|wk)\b"):
        f.roles = ["wicketkeeper"]
        chips.append(Chip("roles", "Role", "Wicketkeeper"))
    elif st.take(r"\b(all[ -]?rounders?)\b"):
        f.roles = ["all_rounder"]
        chips.append(Chip("roles", "Role", "All-rounder"))
    if st.take(r"\b(left[ -]hand(ed)?|left[ -]handers?|lefties|left handed batters?)\b"):
        f.batting_hands = ["left"]
        chips.append(Chip("batting_hands", "Batting hand", "Left"))
    elif st.take(r"\b(right[ -]hand(ed)?|right[ -]handers?)\b"):
        f.batting_hands = ["right"]
        chips.append(Chip("batting_hands", "Batting hand", "Right"))
    if st.take(r"\b(active|current)\b"):
        f.status = "active"
        chips.append(Chip("status", "Status", "Active"))
    elif st.take(r"\b(retired|former|inactive)\b"):
        f.status = "inactive"
        chips.append(Chip("status", "Status", "Not active"))

    # ---- results
    if st.take(r"\bin (wins|victories|winning causes?|won matches|matches won)\b|\bwinning cause\b"):
        f.results = ["won"]
    elif st.take(r"\bin (losses|defeats|losing causes?|lost matches|matches lost)\b|\blosing cause\b"):
        f.results = ["lost"]
    elif st.take(r"\bin (draws|drawn matches|drawn tests)\b"):
        f.results = ["drawn"]
    if f.results:
        chips.append(Chip("results", "Result", f.results[0].replace("_", " ").title()))

    # "foreign / visiting / overseas players" describe who, not where (read before "overseas" as a venue)
    foreign_players = st.take(r"\b(foreign(ers)?|visiting|touring|overseas (?=(players?|batters?|batsm[ae]n|bowlers?|spinners?|pacers?|seamers?|cricketers?|stars?)\b))")

    # ---- venue relation
    if st.take(r"\b(overseas|abroad|outside (their |his )?(home|own) country)\b"):
        f.venue_relation = ["away", "neutral"]
        chips.append(Chip("venue_relation", "Venue", "Overseas (away + neutral)"))
    elif st.take(r"\b(away from home|away)\b"):
        f.venue_relation = ["away"]
        chips.append(Chip("venue_relation", "Venue", "Away"))
    elif st.take(r"\b(at home|home)\b"):
        f.venue_relation = ["home"]
        chips.append(Chip("venue_relation", "Venue", "Home"))
    elif st.take(r"\b(neutral venues?|neutral)\b"):
        f.venue_relation = ["neutral"]
        chips.append(Chip("venue_relation", "Venue", "Neutral"))

    # ---- opposition: "against Australia", "vs England and India"
    group_re = "|".join(sorted(map(re.escape, GROUP_WORDS), key=len, reverse=True))
    sep = r"(?:\s*(?:,|\band\b|&|\bor\b)\s*|\s+)"
    list_re = rf"{C}(?:{sep}{C})*"
    for m in st.take_all(rf"\b(?:against|vs|versus|v)\s+(?:the\s+)?({list_re})\b"):
        for c in re.findall(C, m.group(1)):
            name = _resolve_country(c)
            if name and name not in f.opposition:
                f.opposition.append(name)
    if f.opposition:
        chips.append(Chip("opposition", "Opposition", ", ".join(f.opposition)))

    # ---- venue: "in Australia", "in SENA", "in England, South Africa and Australia"
    vlist = rf"(?:(?:{group_re})|{C})(?:{sep}(?:(?:{group_re})|{C}))*"
    for m in st.take_all(rf"\b(?:in|at|across|on)\s+(?:the\s+)?({vlist})(?:\s+(?:countries|conditions|soil|pitches|grounds|venues))?\b"):
        _add_places(m.group(1), f, C, group_re)
    # "SENA Tests", "subcontinent conditions" without a preposition
    for m in st.take_all(rf"(?<!south )\b({group_re})\b"):
        g = GROUP_WORDS[m.group(1)]
        if g not in f.venue_groups:
            f.venue_groups.append(g)
    if f.venue_countries:
        chips.append(Chip("venue_countries", "Venue country", ", ".join(f.venue_countries)))
    if f.venue_groups:
        chips.append(Chip("venue_groups", "Venue group", ", ".join(geography.GROUPS[g]["label"] for g in f.venue_groups)))

    # ---- excluded nationality: "non-Indian", "not from India", "excluding Indians", "foreign players in India"
    dem_re = "|".join(sorted(map(re.escape, DEMONYMS), key=len, reverse=True))
    neg = r"(?:non|not|excluding|except|other than|apart from|besides)"
    for m in st.take_all(rf"\b{neg}[ -]?(?:the\s+|an?\s+)?({dem_re})\b"):
        name = DEMONYMS[m.group(1)]
        if name not in f.exclude_nationality:
            f.exclude_nationality.append(name)
    for m in st.take_all(rf"\b(?:not from|not by|excluding|except|other than|apart from)\s+(?:the\s+)?({list_re})\b"):
        for c in re.findall(C, m.group(1)):
            name = _resolve_country(c)
            if name and name not in f.exclude_nationality:
                f.exclude_nationality.append(name)
    if foreign_players:
        if len(f.venue_countries) == 1:
            if f.venue_countries[0] not in f.exclude_nationality:
                f.exclude_nationality.append(f.venue_countries[0])
        elif not f.venue_relation:
            f.venue_relation = ["away", "neutral"]
            chips.append(Chip("venue_relation", "Venue", "Overseas (away + neutral)"))
    if f.exclude_nationality:
        chips.append(Chip("exclude_nationality", "Excluding players from", ", ".join(f.exclude_nationality)))

    # ---- nationality: demonyms, "by India", "India's", bare country names
    for m in st.take_all(rf"\b({dem_re})\b"):
        name = DEMONYMS[m.group(1)]
        if name not in f.nationality:
            f.nationality.append(name)
    for m in st.take_all(rf"\b(?:by|for|from)\s+(?:the\s+)?({list_re})\b"):
        for c in re.findall(C, m.group(1)):
            name = _resolve_country(c)
            if name and name not in f.nationality:
                f.nationality.append(name)
    for m in st.take_all(rf"\b{C}\b"):
        name = _resolve_country(m.group(1))
        if name and name not in f.nationality:
            f.nationality.append(name)
            warnings.append(f"“{m.group(1)}” had no “in”, “against” or “by”, so it was read as the players' side. "
                            "Edit it if you meant the venue or the opposition.")
    if f.nationality:
        chips.append(Chip("nationality", "Players from", ", ".join(f.nationality)))

    # ---- player name from what is left
    player = None
    leftovers = [(i, w) for i, w in st.leftover() if w not in STOPWORDS and not w.isdigit()]
    if leftovers and db is not None:
        player, alternatives, used_words = _find_player(db, leftovers)
        if player:
            f.player_ids = [player["id"]]
            chips.append(Chip("player_ids", "Player", player["name"]))
            leftovers = [lw for lw in leftovers if lw[1] not in used_words]
            if alternatives:
                warnings.append("Several players match that name; showing " + player["name"] + ". Others: "
                                + ", ".join(a["name"] for a in alternatives) + ".")

    # "best spinner", "top batters", "leading keeper": the headline statistic for that kind of player.
    implied = None
    if metric_key is None and not f.player_ids:
        if f.bowling_types or re.search(r"\b(bowlers?|spinners?|pacers?|seamers?|quicks?|pacemen|fast bowlers?)\b", st.text):
            implied = ("wickets", "most wickets")
        elif f.roles == ["wicketkeeper"]:
            implied = ("dismissals", "most dismissals")
        elif re.search(r"\b(fielders?)\b", st.text):
            implied = ("catches", "most catches")
        elif f.batting_position_from or re.search(r"\b(batters?|batsm[ae]n|batswom[ae]n|openers?|run[ -]?scorers?|finishers?)\b", st.text):
            implied = ("strike_rate", "highest strike rate") if re.search(r"\bfinishers?\b", st.text) else ("runs", "most runs")
        if implied:
            metric_key = implied[0]
            st.take_all(r"\b(finishers?|batters?|batsm[ae]n|batswom[ae]n|openers?|run[ -]?scorers?|bowlers?|fielders?)\b")
            warnings.append(f"No statistic named, so “best” was read as {implied[1]}. Change the statistic to rank another way.")
    # ---- discipline when no metric word ("Kohli's Test stats in Australia")
    mode = "ranking"
    if f.player_ids and (metric_key is None or explicit_dir is None):
        mode = "player"
    if metric_key is None:
        if not f.player_ids:
            err = _error("I couldn't find a statistic in that question.", st, chips, warnings,
                         hint="Try naming a statistic such as runs, hundreds, average, wickets, economy or five-wicket hauls.")
            # What *was* understood, so a rephrased version of the question can keep it.
            err["partial_filters"] = f.model_dump(mode="json")
            return err
        metric_key = "wickets" if bowling_ctx and not re.search(r"\bbatting\b", st.text) else \
            "catches" if FIELDING_CONTEXT.search(st.text) else "runs"
    m = catalog.metric(metric_key)
    if not formats:
        formats = ["Test"] if m.key not in ("economy",) else ["ODI"]
        chips.append(Chip("formats", "Format", ", ".join(formats), source="default"))
        warnings.append(f"No format named, so {formats[0]} was used.")
    else:
        chips.insert(0, Chip("formats", "Format", ", ".join(formats)))
    f.formats = formats
    if f.gender == "male":
        chips.append(Chip("gender", "Gender", "Men", source="default"))
    if m.key == "ten_wickets" and not any(x in catalog.MULTI_INNINGS_FORMATS for x in formats):
        warnings.append("Ten-wicket match hauls only exist in multi-innings cricket (Tests and first-class).")

    order_by = "value"
    aggregation, split_by = "combined", "venue_country"
    if view in ("innings", "match"):
        if m.discipline == catalog.BOWLING:
            metric_key = "innings_figures" if view == "innings" else "match_figures"
        else:
            metric_key = "innings_score" if view == "innings" else "match_runs"
        m = catalog.metric(metric_key)
        if f.player_ids:          # one player's innings in order; a ranking otherwise
            order_by = "date"
        mode = "ranking"
        chips.append(Chip("view", "View", "Innings by innings" if view == "innings" else "Match totals"))
    elif view:
        aggregation, split_by = "split", view
        labels = {"year": "By year", "season": "By season", "venue_country": "By host country",
                  "opposition": "By opposition", "ground": "By ground", "tournament": "By series"}
        chips.append(Chip("view", "View", labels[view]))
        if f.player_ids:
            mode = "ranking"

    sort_dir = None
    if explicit_dir == "asc":
        sort_dir = "asc"
    elif explicit_dir == "worst":
        sort_dir = "asc" if m.higher_is_better else "desc"
    if m.level != catalog.PLAYER:
        sort_dir = "asc" if order_by == "date" else None
    query = RecordQuery(metric=metric_key, sort_dir=sort_dir, filters=f, qualification=qual, conditions=conditions,
                        order_by=order_by, aggregation=aggregation, split_by=split_by)
    chips.insert(0, Chip("metric", "Statistic", m.label))
    if order_by == "date":
        chips.insert(1, Chip("sort_dir", "Order", "Oldest first" if sort_dir == "asc" else "Newest first"))
    elif sort_dir:
        chips.insert(1, Chip("sort_dir", "Order", "Lowest first" if sort_dir == "asc" else "Highest first"))
    defaults = catalog.default_qualification(m, formats) if not f.player_ids else {}
    for k, v in defaults.items():
        if getattr(qual, k) is None:
            chips.append(Chip(f"qualification.{k}", "Minimum", f"{v} {k.replace('min_', '')}", source="default"))
    ignored = [w for _, w in leftovers]
    if ignored:
        warnings.append("Not used: " + ", ".join(f"“{w}”" for w in ignored) + ".")
    return {
        "ok": True, "question": raw, "mode": mode, "query": query.model_dump(mode="json"),
        "chips": [c.__dict__ for c in chips], "ignored": ignored, "warnings": warnings,
        "player": player,
    }


def _ordinal(n: int) -> str:
    return {1: "1st", 2: "2nd", 3: "3rd", 4: "4th"}[n]


def _add_places(blob: str, f: Filters, C: str, group_re: str) -> None:
    for c in re.findall(C, blob):
        name = _resolve_country(c)
        if name and name not in f.venue_countries:
            f.venue_countries.append(name)
    blob = re.sub(rf"\b{C}\b", " ", blob)   # "south africa" is a country, not the Africa group
    for g in re.findall(rf"\b({group_re})\b", blob):
        key = GROUP_WORDS[g]
        if key not in f.venue_groups:
            f.venue_groups.append(key)


def _parse_years(st: _State, f: Filters, chips: List[Chip], today: date) -> None:
    y = r"((?:19|20)\d{2})"
    lo = hi = None
    if m := st.take(rf"\b(?:between|from)\s+{y}\s+(?:and|to|until|till)\s+{y}\b") or st.take(rf"\b{y}\s+to\s+{y}\b"):
        lo, hi = sorted((int(m.group(1)), int(m.group(2))))
    elif m := st.take(rf"\bin the\s+((?:19|20)\d)0s\b"):
        lo = int(m.group(1)) * 10
        hi = lo + 9
    elif m := st.take(r"\b(?:in the )?(?:last|past)\s+(\d+)\s+years\b"):
        lo, hi = today.year - int(m.group(1)) + 1, today.year
    else:
        if m := st.take(rf"\b(?:since|after|from)\s+{y}\b"):
            lo = int(m.group(1)) + (1 if "after" in m.group(0) else 0)
        if m := st.take(rf"\b(?:before|until|till|up to)\s+{y}\b"):
            hi = int(m.group(1)) - (1 if "before" in m.group(0) else 0)
        if lo is None and hi is None and (m := st.take(rf"\b(?:in|during)\s+{y}\b")):
            lo = hi = int(m.group(1))
    if lo is not None:
        f.date_from = date(lo, 1, 1)
    if hi is not None:
        f.date_to = date(hi, 12, 31)
    if lo is not None or hi is not None:
        label = f"{lo or '…'}–{hi or 'now'}" if lo != hi else str(lo)
        chips.append(Chip("dates", "Years", label))


_popularity: Optional[Dict[str, int]] = None


def clear_cache() -> None:
    global _popularity
    _popularity = None


def _appearances(db: Session) -> Dict[str, int]:
    """Matches per player (playing XIs), used only to order players who share a name."""
    global _popularity
    if _popularity is None:
        _popularity = {pid: n for pid, n in db.execute(text(
            "SELECT player_id, COUNT(*) FROM match_appearances GROUP BY 1"))}
    return _popularity


def _find_player(db: Session, leftovers: List[Tuple[int, str]]):
    """Best player for the longest run of leftover words. Every word in the phrase must match a name exactly."""
    words = [w for _, w in leftovers]
    directory = player_search.get_directory(db)
    pop = _appearances(db)
    for size in range(min(4, len(words)), 0, -1):
        for start in range(0, len(words) - size + 1):
            phrase = words[start:start + size]
            if len(" ".join(phrase)) < 3:
                continue
            hits = None
            for tok in phrase:
                exact = {pid for pid, sc in directory.name_index.lookup(tok, fuzzy=False).items() if sc >= 1.0}
                hits = exact if hits is None else hits & exact
            if not hits:
                continue
            ranked = sorted(hits, key=lambda pid: (-pop.get(pid, 0), directory.players[pid].name))
            best = ranked[0]
            if pop.get(best, 0) == 0:
                continue
            alts = [pid for pid in ranked[1:4] if pop.get(pid, 0) >= max(5, 0.25 * pop.get(best, 0))]
            entry = directory.players[best]
            return ({"id": best, "name": entry.name, "nationality": entry.nationality},
                    [{"id": a, "name": directory.players[a].name} for a in alts], set(phrase))
    return None, [], set()


def _error(message: str, st: Optional[_State] = None, chips=None, warnings=None, hint: Optional[str] = None) -> dict:
    return {"ok": False, "error": message, "hint": hint or "Try something like “Most ODI runs by Indians in Australia”.",
            "chips": [c.__dict__ for c in (chips or [])], "warnings": warnings or [],
            "ignored": [w for _, w in st.leftover()] if st else []}


# Example questions for the search page. These are questions, not results: every ranking shown for them is
# computed live by the engine.
POPULAR = [
    {"question": "Most Test hundreds by Indians in SENA", "tag": "Batting"},
    {"question": "Most ODI runs by Indians in Australia", "tag": "Batting"},
    {"question": "Highest Test batting average in England", "tag": "Batting"},
    {"question": "Most wickets by Indian fast bowlers in SENA Tests", "tag": "Bowling"},
    {"question": "Most five-wicket hauls in South Africa", "tag": "Bowling"},
    {"question": "Highest individual scores by Indian players in Australia", "tag": "Innings"},
    {"question": "Most fourth-innings hundreds in Test cricket", "tag": "Batting"},
    {"question": "Best Test batting averages against Australia away from home", "tag": "Batting"},
    {"question": "Most wickets in overseas Tests between 2010 and 2025", "tag": "Bowling"},
    {"question": "Highest strike rates in T20Is in India", "tag": "Batting"},
    {"question": "Best bowling figures in an ODI World Cup", "tag": "Innings"},
    {"question": "Most catches in Test cricket", "tag": "Fielding"},
]
