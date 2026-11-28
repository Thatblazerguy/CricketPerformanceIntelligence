"""Venue geography for the records engine.

Geographic filters always use the country of the *venue* where the match was
played (``venues.country``), never the opposition's nationality.

Normalisation (shared with Team & Venue Analytics via ``norm_country``):
England's home matches in Wales are played under one board (ECB), so venues in
Wales count as England, as they do in official records. The USA and UAE have
two spellings in the sources. Everything else is the stored venue country.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Set

from app.analytics.competition_common import norm_country

# Country groups. Members are display names as stored in ``venues.country``
# (after normalisation, so "England" already includes Wales).
GROUPS: Dict[str, dict] = {
    "SENA": {
        "label": "SENA",
        "description": "South Africa, England, New Zealand and Australia",
        "countries": ["South Africa", "England", "New Zealand", "Australia"],
    },
    "SUBCONTINENT": {
        "label": "Subcontinent",
        "description": "India, Pakistan, Sri Lanka and Bangladesh",
        "countries": ["India", "Pakistan", "Sri Lanka", "Bangladesh"],
    },
    "ASIA": {
        "label": "Asia",
        "description": "Every Asian venue country in the data, including the UAE",
        "countries": [
            "India", "Pakistan", "Sri Lanka", "Bangladesh", "United Arab Emirates", "Afghanistan", "Nepal",
            "Oman", "Qatar", "Kuwait", "Bahrain", "Saudi Arabia", "Malaysia", "Singapore", "Thailand",
            "Hong Kong", "China", "Japan", "South Korea", "Indonesia", "Philippines", "Myanmar", "Cambodia",
            "Bhutan", "Maldives", "Mongolia", "Iran",
        ],
    },
    "WEST_INDIES": {
        "label": "West Indies",
        "description": "Caribbean venues (stored as West Indies)",
        "countries": ["West Indies"],
    },
    "AFRICA": {
        "label": "Africa",
        "description": "Every African venue country in the data",
        "countries": [
            "South Africa", "Zimbabwe", "Kenya", "Namibia", "Uganda", "Nigeria", "Tanzania", "Rwanda", "Ghana",
            "Botswana", "Eswatini", "Malawi", "Mozambique", "Sierra Leone", "Cameroon", "Lesotho", "Zambia",
            "Gambia", "Ivory Coast", "Seychelles", "Mali", "St Helena",
        ],
    },
}

# Pseudo-groups defined relative to the player's own side, not by country lists.
RELATION_GROUPS = {
    "OVERSEAS": {"label": "Overseas", "description": "Away or neutral: any venue outside the player's home country",
                 "relations": ["away", "neutral"]},
    "HOME": {"label": "Home", "description": "Venue in the player's own country", "relations": ["home"]},
}

_DISPLAY = {"wales": "England", "usa": "United States of America", "united states": "United States of America",
            "uae": "United Arab Emirates"}


def display_country(value: Optional[str]) -> Optional[str]:
    """Venue country as shown to users, after board-level normalisation."""
    if not value:
        return None
    return _DISPLAY.get(value.strip().casefold(), value.strip())


def sql_norm(expr: str) -> str:
    """SQL expression equivalent to ``norm_country`` (lower-cased, aliases applied)."""
    return (f"CASE lower(trim({expr})) WHEN 'wales' THEN 'england' WHEN 'usa' THEN 'united states of america' "
            f"WHEN 'united states' THEN 'united states of america' WHEN 'uae' THEN 'united arab emirates' "
            f"ELSE lower(trim({expr})) END")


def resolve_countries(countries: Iterable[str] = (), groups: Iterable[str] = ()) -> List[str]:
    """Normalised (lower-case) venue countries for explicit countries plus country groups."""
    out: Set[str] = set()
    for c in countries or ():
        n = norm_country(c)
        if n:
            out.add(n)
    for g in groups or ():
        spec = GROUPS.get(str(g).upper())
        if spec is None:
            raise ValueError(f"Unknown country group: {g}")
        out.update(norm_country(c) for c in spec["countries"])
    return sorted(out)


def group_for(name: str) -> Optional[str]:
    key = name.strip().upper().replace(" ", "_").replace("-", "_")
    if key in GROUPS or key in RELATION_GROUPS:
        return key
    return None
