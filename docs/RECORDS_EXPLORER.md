# Records Explorer and Advanced Player Search

One records engine serves two features:

* **Records Explorer** (`/records`): ask a question in plain English, see how it was
  read, edit any filter, and rank players.
* **Advanced Player Search** (`/players?mode=advanced`): one player's batting,
  bowling and fielding under any conditions, shown combined, country by country,
  as the full career, or as home / away / neutral.

Both send the same structured query (`app/records/query.py: RecordQuery`) to the
same engine (`app/records/engine.py`). A split in Player Search therefore always
agrees with the matching ranking in Records Explorer.

## Data path (no separate statistics store)

```
canonical_matches                     one row per real match + coverage class (dedupes sources)
 ├─ ball-by-ball (primary)            scouting_bat_innings / scouting_bowl_innings / scouting_field_innings
 │                                    (persisted per player-innings from deliveries; refreshed on import)
 ├─ scorecards (secondary)            scorecard_batting / scorecard_bowling, validated innings only
 └─ match_appearances                 playing XIs (a match counts even if the player did not bat or bowl)
```

The per-innings tables are the existing scouting aggregates, extended with
`maidens` and a fielding table (`scouting_field_innings`). New imports keep them
current through `app.ingestion.dependent_refresh` as before.

**Precedence per (canonical match, innings, player)** follows `app/hybrid/reconcile.py`:
complete ball-by-ball wins. Where delivery data is partial or absent, a validated
scorecard is used. Scorecards that disagree leave the value unresolved (NULL).

**Unknown is never zero.** Each component is summed only over the innings that
record it. Every metric carries a status:

* `verified`: every innings records the field.
* `incomplete`: computed from the innings that do (shown with †).
* `unavailable`: no innings in scope records it.

## Cricket rules

| Metric | Rule |
|---|---|
| Batting average | runs ÷ dismissals (never an average of averages). Not out, retired hurt and retired not out are not dismissals. |
| Strike rate | 100 × runs ÷ balls faced (wides are not balls faced; no-balls are). |
| Economy / bowling average / bowling SR | 6 × runs ÷ legal balls; runs ÷ wickets; legal balls ÷ wickets. Bowler runs exclude byes, leg-byes and penalties. |
| Wickets | Bowler-credited dismissals only (no run outs or retirements). |
| 5w / 10w | ≥5 in one innings; ≥10 in one match (multi-innings formats only). |
| 100s / 200s / 300s / 50s | 100s counts every innings of 100+ (as official records do); 50s are 50–99. |
| Maidens | An over bowled entirely by one bowler, ≥6 legal balls, no runs charged to the bowler. |
| Catches | Includes caught-and-bowled, credited to the bowler (Cricsheet names no fielder for it). |
| Super overs | Excluded everywhere. |

**Geography** always uses the venue's country. Wales counts as England, since one board
(the ECB) hosts there. The groups are: SENA (South Africa, England, New Zealand,
Australia); Subcontinent (India, Pakistan, Sri Lanka, Bangladesh); Asia; West
Indies; Africa.

**Home, away and neutral** compare the venue country with each side's verified
country. Matches where either is unknown are left out of home/away filters,
which covers most franchise and domestic cricket. **Overseas** means away plus
neutral.

**"Players from"**: in internationals, the side the player represented in that
match. In domestic and franchise cricket, the player's recorded nationality.

## Natural language

`app/records/interpreter.py` is a deterministic rule-based parser. No model is
involved and no statistics are produced there. It recognises:

* metrics, formats and competitions (IPL, World Cups, the Ashes and others,
  resolved to exact tournament ids);
* venue countries and groups, opposition, demonyms, years, innings numbers,
  results and pace/spin;
* minimum qualifications ("minimum 20 innings") and conditions ("average above
  50");
* player names, matched only when every word matches a recorded name.

Each recognised part becomes an editable chip. Unused words are listed. A
question without a statistic or player returns an explanation instead of a
guess.

## Statsguru-style filters and view formats

On top of format, venue, opposition, series, years, innings and result, the filter panel offers:

| Filter | Basis |
|---|---|
| Toss won / lost; batting first / fielding first | Recorded toss winner and decision, relative to the player's side (known for every match). Fielding first = chasing in limited-overs cricket. |
| Season | The season label stored with the match ("2023", "2023/24"). |
| Series type (2 / 3–4 / 5+ teams) | Distinct teams under the series' tournament id. |
| Career debut / last match | First / last match in the selected formats. Debuts are only counted once the source is reasonably complete (a year after the data starts; 2006 for men's Tests, 2003 for men's ODIs), so pre-coverage careers never show a false "debut". |
| Age at start of match | Whole years on the match's start date, from the player's date of birth. Players with no recorded date of birth are left out (a note says so). Dates of birth come from official profiles where seeded, otherwise from Wikidata (see below). |
| Batting position, runs in the innings, out / not out, dismissal type | Conditions on the batting innings. They apply to batting figures only (bowling results say so), and a match then counts only through a matching innings. |

**View formats:** overall figures; innings by innings (single innings, ranked or chronological);
match totals (all innings of one match: batting runs, or bowling figures); split by host country,
opposition, year, season, series, ground, team, home/away or format.

**Not available** (shown greyed out with the reason): captaincy, designated wicketkeeper, day/night,
batting hand (too sparse), match involving captains, match stage. Cricsheet does not record them, and
Wikidata has batting hand for only a few dozen cricketers, so it cannot fill that gap.

**Dates of birth (Wikidata).** `scripts/enrich_wikidata_birth_dates.py` joins Wikidata's ESPNcricinfo
player ID (P2697) to the `cricinfo` IDs from Cricsheet's people register and stores day-precision
dates as `date_of_birth` attributes (source `Wikidata Q…`, confidence medium; CC0 data). Conflicting
Wikidata entries are skipped, and so is any date that would make a player younger than 13 or older
than 55 in a recorded match (this catches IDs attached to a namesake). Re-running replaces earlier
Wikidata rows and keeps other sources, which outrank it. Restart the API afterwards. Coverage
(Nov 2026): about 7,300 players, including 96% of men's Test, 91% of men's ODI and 83% of men's T20
players, but only 33–48% of women's and associate T20I players.

## Records assistant (chat)

`/records?mode=chat`. Ask loosely and follow up ("what about England?", "only since 2015").

1. The deterministic interpreter reads the message. If it understands all of it, that query runs.
2. Otherwise a small **local** model (Ollama, `llama3.2:3b` by default) rewrites the message plus the
   previous search into one standalone question in the interpreter's vocabulary. The model only
   rephrases. It never sees or produces statistics.
3. The interpreter turns that question into editable chips, the engine runs it, and the reply is a
   template filled from the engine's rows. Each answer opens as a full search with all filters.

If Ollama is not running, the assistant says so and still answers clearly worded questions.

```
ollama serve                 # if not already running
ollama pull llama3.2:3b      # ~2 GB, the default
# optional: CPI_CHAT_MODEL=llama3.1:8b-instruct-q4_K_M  OLLAMA_HOST=http://127.0.0.1:11434
```

Endpoints: `POST /records/chat` `{message, history}` and `GET /records/chat/status`.

## Coverage indicators

* **Scope notes:** where the format's data starts, the thin early-Cricsheet years
  (men's Tests before 2006, ODIs before 2003), partial matches, and the basis for
  home/away and nationality.
* **Row flags:** *career predates data* (first recorded match within a year of
  the start of the data), *sparse-era matches*, *scorecard data*, *partial match
  data*.

## Performance

* All filtering and aggregation run in one SQL statement over the per-innings
  tables. The browser receives at most 500 rows.
* Nested loops are disabled for that statement only, because the planner
  under-estimates the filtered match set.
* Results are cached per normalised query. The caches are cleared by
  `app.services.data_version` when new matches arrive.
* Warm timings on the full dataset (23k matches):
  * Test, ODI and single-player queries: 0.05–0.4 s.
  * The broadest T20 rankings (~15k matches): 2–3.5 s, then cached.

## Setup

```
cd backend && .venv/bin/alembic upgrade head
.venv/bin/python -m scripts.build_records_support   # ~1 min: fielding table, maidens, dismissal-flag repair
```

## Validation

`tests/integration/test_records_engine.py` checks engine figures against
independent SQL over raw deliveries and wickets, and against published records
whose matches fall inside Cricsheet's coverage:

* Kohli: 12 Test hundreds in SENA. Career 123 Tests, 9,230 runs, 30 hundreds,
  average 46.85. In Australia 1,542 runs; England 1,096; South Africa 891;
  121 Test catches.
* Younis Khan: 5 fourth-innings Test hundreds (most).
* Country-wise rows sum to combined; home + away + neutral equals the career.
* Five-wicket hauls match raw wicket counts. Persisted maidens match the hybrid
  career engine's independent per-over computation.
* A synthetic scorecard-only match (inside a rolled-back transaction) is counted
  once, flagged as scorecard data, leaves unknown balls unknown, and takes its
  geography from the match venue.

Known gaps that affect rankings are reported in the UI, not hidden. Matches before
Dec 2001 (Tests) and Jun 2002 (ODIs) are not in any integrated source. So, for
example, Tendulkar shows 6 of his SENA Test hundreds, and Dravid's 233 at Adelaide
(Dec 2003, missing from Cricsheet) is absent. See `HYBRID_DATA_ARCHITECTURE.md`.

### Data fix made while building this

Cricsheet's newer `retired not out` kind was unknown to
`cricket_rules.is_batter_dismissed`, which treats unknown kinds as dismissals.
45 innings were counted as dismissals. The rule now knows `retired not out`
(not out), `handled the ball`, `hit the ball twice` and `timed out`. The support
script repairs stored rows and rebuilds the affected matches' aggregates.
