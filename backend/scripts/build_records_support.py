"""Prepare stored data for the Records Explorer. Idempotent; safe to re-run.

1. Repair ``wickets.is_batter_dismissed`` wherever it disagrees with the domain
   rule (``app.domain.cricket_rules.is_batter_dismissed``). Older imports marked
   Cricsheet's "retired not out" as a dismissal because the kind was unknown to
   the rule; it is not out (Law 25.4.2). Affected matches have their per-innings
   aggregates rebuilt so averages use the corrected dismissal count.
2. Build ``scouting_field_innings`` (catches / stumpings / run outs per
   innings) when it is empty.
3. Backfill ``scouting_bowl_innings.maidens`` where it is NULL (rows built
   before the column existed). New imports compute it during the normal refresh.

Usage: cd backend && .venv/bin/python -m scripts.build_records_support [--dry-run]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.analytics import scouting_aggregates  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.domain.cricket_rules import is_batter_dismissed  # noqa: E402


def repair_dismissals(db, dry_run: bool) -> dict:
    kinds = [k for (k,) in db.execute(text("SELECT DISTINCT dismissal_type FROM wickets"))]
    fixed, matches = 0, set()
    for kind in kinds:
        expected = is_batter_dismissed(kind)
        rows = db.execute(text("""
            SELECT w.id, mi.match_id FROM wickets w JOIN deliveries d ON d.id = w.delivery_id
            JOIN match_innings mi ON mi.id = d.innings_id
            WHERE w.dismissal_type = :k AND w.is_batter_dismissed <> :e"""), {"k": kind, "e": expected}).all()
        if not rows:
            continue
        print(f"  {kind!r}: {len(rows)} rows stored as is_batter_dismissed={not expected}, rule says {expected}")
        fixed += len(rows)
        matches.update(m for _, m in rows)
        if not dry_run:
            db.execute(text("UPDATE wickets SET is_batter_dismissed = :e WHERE id = ANY(:ids)"),
                       {"e": expected, "ids": [w for w, _ in rows]})
    if not dry_run and matches:
        db.commit()
        if scouting_aggregates.tables_exist(db):
            print(f"  rebuilding per-innings aggregates for {len(matches)} matches")
            scouting_aggregates.rebuild_for_matches(db, matches)
    return {"wickets_fixed": fixed, "matches": len(matches)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    db = SessionLocal()
    try:
        t = time.time()
        print("1. Dismissal flags")
        print("  ", repair_dismissals(db, args.dry_run))
        print("2. Fielding per innings")
        if not args.dry_run:
            print("   rows inserted:", scouting_aggregates.backfill_fielding(db))
        print("3. Maidens backfill")
        if args.dry_run:
            scouting_aggregates.ensure_tables(db.connection())
            missing = db.execute(text("SELECT COUNT(*) FROM scouting_bowl_innings WHERE maidens IS NULL")).scalar()
            print(f"   {missing} bowling innings without maidens")
        else:
            print("  ", scouting_aggregates.backfill_maidens(db))
            db.execute(text("ANALYZE scouting_bowl_innings"))
            db.commit()
        print(f"done in {time.time() - t:.0f}s")
    finally:
        db.close()


if __name__ == "__main__":
    main()
