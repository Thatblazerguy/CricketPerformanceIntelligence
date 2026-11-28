"""Structured query object shared by Records Explorer and Advanced Player Search.

The natural-language interpreter produces one of these; the UI lets users edit
every field; the engine executes it. Nothing in here computes statistics.
"""
from __future__ import annotations

from datetime import date
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.records import catalog, geography

Format = Literal["Test", "ODI", "T20I", "T20", "ODM", "MDM"]
Relation = Literal["home", "away", "neutral"]
Result = Literal["won", "lost", "drawn", "tied", "no_result"]
Role = Literal["batter", "bowler", "all_rounder", "wicketkeeper"]
BowlingType = Literal["pace", "spin"]
DismissalType = Literal["caught", "bowled", "lbw", "run out", "stumped", "caught and bowled", "hit wicket", "other"]
TournamentSize = Literal["two", "three_four", "five_plus"]


class Filters(BaseModel):
    formats: List[Format] = Field(default_factory=lambda: ["Test"])
    gender: Literal["male", "female"] = "male"
    # Who the player represented. International formats: the national side in that match.
    # Domestic/franchise formats: the player's recorded nationality.
    nationality: List[str] = Field(default_factory=list)
    exclude_nationality: List[str] = Field(default_factory=list)  # "non-Indian": same basis as nationality, negated
    teams: List[str] = Field(default_factory=list)            # specific sides played for (franchise, county...)
    opposition: List[str] = Field(default_factory=list)
    venue_countries: List[str] = Field(default_factory=list)  # actual venue country
    venue_groups: List[str] = Field(default_factory=list)     # SENA, SUBCONTINENT, ASIA, WEST_INDIES, AFRICA
    venue_relation: List[Relation] = Field(default_factory=list)  # relative to the player's side
    venue_ids: List[str] = Field(default_factory=list)
    tournament_ids: List[str] = Field(default_factory=list)   # series / tournaments
    tournament_query: Optional[str] = None                    # series / tournament name contains
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    innings_numbers: List[int] = Field(default_factory=list)
    results: List[Result] = Field(default_factory=list)       # from the player's side's perspective
    player_ids: List[str] = Field(default_factory=list)
    roles: List[Role] = Field(default_factory=list)
    bowling_types: List[BowlingType] = Field(default_factory=list)
    batting_hands: List[str] = Field(default_factory=list)
    status: Optional[Literal["active", "inactive"]] = None
    debut_from: Optional[int] = None                          # first recorded match year in the selected formats
    debut_to: Optional[int] = None
    age_from: Optional[int] = Field(None, ge=10, le=60)       # age in whole years at the start of the match
    age_to: Optional[int] = Field(None, ge=10, le=60)
    # ---- Statsguru-style match conditions (side level: relative to the player's side)
    toss: Optional[Literal["won", "lost"]] = None
    bat_first: Optional[Literal["batting_first", "fielding_first"]] = None
    seasons: List[str] = Field(default_factory=list)               # season labels as stored ("2023", "2023/24")
    tournament_sizes: List[TournamentSize] = Field(default_factory=list)  # teams in the series / tournament
    involving_player_ids: List[str] = Field(default_factory=list)  # matches in which these players played
    career_match: List[Literal["debut", "last"]] = Field(default_factory=list)  # first / last recorded match in the formats
    # ---- batting-innings conditions (apply to batting figures only)
    batting_position_from: Optional[int] = Field(None, ge=1, le=11)
    batting_position_to: Optional[int] = Field(None, ge=1, le=11)
    runs_from: Optional[int] = Field(None, ge=0)                     # runs scored in the innings
    runs_to: Optional[int] = Field(None, ge=0)
    dismissed: Optional[Literal["out", "not_out"]] = None
    dismissal_types: List[DismissalType] = Field(default_factory=list)

    def batting_conditions(self) -> bool:
        return bool(self.batting_position_from or self.batting_position_to or self.runs_from is not None
                    or self.runs_to is not None or self.dismissed or self.dismissal_types)

    @field_validator("innings_numbers")
    @classmethod
    def _innings(cls, v):
        if any(n not in (1, 2, 3, 4) for n in v):
            raise ValueError("innings_numbers must be between 1 and 4")
        return sorted(set(v))

    @field_validator("venue_groups")
    @classmethod
    def _groups(cls, v):
        out = []
        for g in v:
            key = geography.group_for(g)
            if key is None or key not in geography.GROUPS:
                raise ValueError(f"Unknown country group: {g}")
            out.append(key)
        return out

    @model_validator(mode="after")
    def _check(self):
        if not self.formats:
            raise ValueError("Choose at least one format")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from is after date_to")
        if self.batting_position_from and self.batting_position_to and self.batting_position_from > self.batting_position_to:
            raise ValueError("Batting position 'from' is after 'to'")
        if self.runs_from is not None and self.runs_to is not None and self.runs_from > self.runs_to:
            raise ValueError("Runs 'from' is above 'to'")
        return self


class Condition(BaseModel):
    """A post-aggregation condition such as batting_average >= 50."""
    metric: str
    op: Literal[">=", "<=", ">", "<", "="] = ">="
    value: float

    @field_validator("metric")
    @classmethod
    def _metric(cls, v):
        m = catalog.metric(v)
        if m.level != catalog.PLAYER or m.kind in ("score", "figure"):
            raise ValueError(f"{m.label} cannot be used as a numeric condition")
        return v


class Qualification(BaseModel):
    min_matches: Optional[int] = Field(None, ge=0)
    min_innings: Optional[int] = Field(None, ge=0)
    min_runs: Optional[int] = Field(None, ge=0)
    min_balls: Optional[int] = Field(None, ge=0)
    min_wickets: Optional[int] = Field(None, ge=0)


class RecordQuery(BaseModel):
    metric: str = "runs"
    sort_dir: Optional[Literal["desc", "asc"]] = None   # default: the metric's "best first"
    aggregation: Literal["combined", "split", "comparison"] = "combined"
    split_by: Literal["venue_country", "venue_relation", "opposition", "year", "format", "season", "tournament",
                      "ground", "team"] = "venue_country"
    # Single-innings / single-match lists: rank by the figure, or list chronologically (sort_dir picks the end).
    order_by: Literal["value", "date"] = "value"
    filters: Filters = Field(default_factory=Filters)
    qualification: Qualification = Field(default_factory=Qualification)
    use_default_qualification: bool = True
    conditions: List[Condition] = Field(default_factory=list)
    columns: Optional[List[str]] = None
    limit: int = Field(50, ge=1, le=500)
    offset: int = Field(0, ge=0)

    @field_validator("metric")
    @classmethod
    def _metric(cls, v):
        catalog.metric(v)
        return v

    @field_validator("columns")
    @classmethod
    def _columns(cls, v):
        if v is not None:
            for c in v:
                catalog.metric(c)
        return v

    @property
    def metric_def(self) -> catalog.Metric:
        return catalog.metric(self.metric)

    def effective_dir(self) -> str:
        if self.sort_dir:
            return self.sort_dir
        return "desc" if self.metric_def.higher_is_better else "asc"
