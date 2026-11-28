"""Classify unclassified bowlers from Wikipedia infoboxes and Wikidata (repeatable, idempotent).

Joins Wikidata's ESPNcricinfo player ID (P2697) to the ``cricinfo`` IDs from
Cricsheet's people register, reads each linked English Wikipedia article's
``bowling`` infobox field (falling back to Wikidata P2545), and writes
``bowling_style`` / ``bowling_type`` / ``bowling_arm`` / ``bowling_speed_category`` /
``bowling_style_source_value`` attributes with confidence 'medium'.

Only bowlers without a specific style from another source are filled; re-running
replaces earlier Wikipedia/Wikidata rows and leaves curated sources alone.
Restart the API afterwards so the player directory picks up the new styles.

Usage:  cd backend && .venv/bin/python -m scripts.enrich_bowling_styles
            [--wikidata-csv saved.csv] [--wikitext-cache cache.json] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.hybrid import bowling_styles  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bowling_styles")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wikidata-csv", type=Path, help="Saved SPARQL CSV (item,cricinfo,styleLabel,article)")
    ap.add_argument("--wikitext-cache", type=Path, help="JSON {title: wikitext}; read if present, written after fetching")
    ap.add_argument("--dry-run", action="store_true", help="Report counts and roll back")
    args = ap.parse_args()

    if args.wikidata_csv and args.wikidata_csv.exists():
        body = args.wikidata_csv.read_text(encoding="utf-8")
    else:
        log.info("Querying Wikidata SPARQL endpoint…")
        body = bowling_styles.fetch_wikidata_csv()
        if args.wikidata_csv:
            args.wikidata_csv.write_text(body, encoding="utf-8")
    idx = bowling_styles.parse_wikidata_csv(body)
    log.info("Wikidata: %d cricinfo IDs with an enwiki article, %d with P2545", len(idx.articles), len(idx.styles))

    db = SessionLocal()
    try:
        cids = [c for (c,) in db.execute(text("""SELECT DISTINCT e.external_id FROM player_external_ids e
            JOIN (SELECT DISTINCT bowler_id FROM deliveries) b ON b.bowler_id = e.player_id
            WHERE e.id_scheme = 'cricinfo'""")).all()]
        titles = {t for c in cids for t in idx.articles.get(c, ())}
        cache = {}
        if args.wikitext_cache and args.wikitext_cache.exists():
            cache = json.loads(args.wikitext_cache.read_text(encoding="utf-8"))
        log.info("Fetching %d Wikipedia articles (%d cached)…", len(titles), len(titles & set(cache)))
        wikitext = bowling_styles.fetch_wikitext(
            titles, cache=cache, progress=lambda n, t: n % 1000 == 0 and log.info("  %d / %d", n, t))
        if args.wikitext_cache:
            args.wikitext_cache.write_text(json.dumps(wikitext), encoding="utf-8")

        stats = bowling_styles.apply_styles(db, idx, wikitext)
        for key, value in stats.items():
            log.info("%-26s %s", key, value)
        if args.dry_run:
            db.rollback()
            log.info("Dry run: rolled back")
        else:
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
