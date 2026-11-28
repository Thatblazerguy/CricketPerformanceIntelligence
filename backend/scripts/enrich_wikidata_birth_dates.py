"""Load players' dates of birth from Wikidata (repeatable, idempotent).

Joins Wikidata's ESPNcricinfo player ID (P2697) to the ``cricinfo`` IDs from
Cricsheet's people register (``player_external_ids``), and stores each date as
a ``date_of_birth`` player attribute with source ``Wikidata Q…`` and confidence
'medium'. Re-running replaces earlier Wikidata rows; other sources are kept.

Run ``scripts.backfill_hybrid_registry`` first so the cricinfo IDs exist.
Restart the API afterwards so the player directory picks up the new dates.

Usage:  cd backend && .venv/bin/python -m scripts.enrich_wikidata_birth_dates [--csv saved.csv] [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.session import SessionLocal  # noqa: E402
from app.hybrid import wikidata  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("wikidata_dob")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--csv", type=Path, help="Use a saved SPARQL CSV result instead of querying Wikidata")
    ap.add_argument("--dry-run", action="store_true", help="Report counts and roll back")
    args = ap.parse_args()

    if args.csv:
        body = args.csv.read_text(encoding="utf-8")
    else:
        log.info("Querying Wikidata SPARQL endpoint…")
        body = wikidata.fetch_csv()
    records, stats = wikidata.parse_csv(body)
    log.info("Wikidata: %s", stats)

    db = SessionLocal()
    try:
        result = wikidata.apply_birth_dates(db, records)
        log.info("Database: %s", result)
        if args.dry_run:
            db.rollback()
            log.info("Dry run: rolled back")
        else:
            db.commit()
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
