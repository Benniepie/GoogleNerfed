#!/usr/bin/env python3
"""
Safely previews or deletes Telegram cross-promo spam rows from radar_history.db
using Python Unicode case-folding (avoids SQLite's ASCII-only LOWER() bug!).

Usage:
  python scripts/purge_spam_from_db.py --db data/radar_history.db --dry-run
  python scripts/purge_spam_from_db.py --db data/radar_history.db --execute
"""

import argparse
import sqlite3
from pathlib import Path

SPAM_SUBSTRINGS = (
    "подпис",
    "перейти на канал",
    "осведомительные каналы",
    "ограничение от интернета",
    "мобильная связь",
    "европейских дронов",
    "исчисляется сотнями",
    "повышенной готовности",
    "аэропорты закрывают",
    "звуковое оповещение",
    "опасность атак беспилотников в россии усиливается",
)

SIGNOFF_LOCATIONS = (
    "всем тихой ночи",
    "скучного дежурства",
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Preview or purge Telegram cross-promo/spam rows from radar_history.db."
    )
    parser.add_argument(
        "--db",
        default="data/radar_history.db",
        help="Path to radar_history.db (default: data/radar_history.db)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview matched rows without deleting (default behavior unless --execute is passed)",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually delete matched rows and VACUUM the database",
    )
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        raise SystemExit(f"ERROR: Database not found at {db_path}")

    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.create_function("PYLOWER", 1, lambda s: s.lower().strip() if s else "")
    cur = conn.cursor()

    where_clauses = ["PYLOWER(COALESCE(threat, '')) LIKE ?" for _ in SPAM_SUBSTRINGS]
    params = [f"%{s}%" for s in SPAM_SUBSTRINGS]

    for loc in SIGNOFF_LOCATIONS:
        where_clauses.append("PYLOWER(COALESCE(nominatim_query, '')) LIKE ?")
        params.append(f"%{loc}%")

    where_sql = " OR ".join(where_clauses)

    total_before = cur.execute("SELECT COUNT(*) FROM radar_alerts_history").fetchone()[0]
    match_count = cur.execute(
        f"SELECT COUNT(*) FROM radar_alerts_history WHERE {where_sql}", params
    ).fetchone()[0]

    print(f"Database                   : {db_path}")
    print(f"Total rows currently in DB : {total_before:,}")
    print(f"Matched spam/signoff rows  : {match_count:,} ({100.0 * match_count / max(1, total_before):.2f}%)")

    sample = cur.execute(
        f"SELECT threat, COUNT(*) c FROM radar_alerts_history WHERE {where_sql} "
        "GROUP BY threat ORDER BY c DESC LIMIT 12",
        params,
    ).fetchall()
    print("\nTop matched threat strings:")
    for t, c in sample:
        print(f"  {c:6d} | {str(t)[:100]}")

    if not args.execute:
        print("\n[DRY-RUN] No rows deleted. Re-run with --execute to apply.")
    else:
        cur.execute(f"DELETE FROM radar_alerts_history WHERE {where_sql}", params)
        conn.commit()
        cur.execute("VACUUM")
        remaining = cur.execute("SELECT COUNT(*) FROM radar_alerts_history").fetchone()[0]
        print(f"\n[DONE] Deleted {match_count:,} rows and vacuumed DB. Remaining rows: {remaining:,}")

    conn.close()


if __name__ == "__main__":
    main()
