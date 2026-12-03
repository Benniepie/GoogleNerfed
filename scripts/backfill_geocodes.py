#!/usr/bin/env python3
"""
Retroactively applies geocode_cache.json AND curated fixes for the top recurring
unresolved nominatim_query patterns directly to radar_history.db.
Uses Python Unicode case-folding so Russian Cyrillic matches reliably!
Safe to re-run (idempotent).

Usage:
  python scripts/backfill_geocodes.py --data-dir data
  python scripts/backfill_geocodes.py --data-dir /app/data --dry-run
"""

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

# Allow running from repo root or scripts/
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from telegram_shared import resolve_data_dir
except ImportError:
    def resolve_data_dir() -> Path:
        return Path("data")


MANUAL_COORDS: dict[str, tuple[str, float, float]] = {
    "крым": ("Crimea", 45.28, 34.10),
    "крыма, республика крым": ("Crimea", 45.28, 34.10),
    "крым и севастополь, республика крым": ("Crimea & Sevastopol", 45.10, 33.90),
    "республика крым и севастополь": ("Crimea & Sevastopol", 45.10, 33.90),
    "севастополь, крым": ("Sevastopol", 44.6167, 33.5254),
    "приазовье краснодарский край": ("Priazovye (Krasnodar Azov Coast)", 46.30, 38.25),
    "приазовье краснодарского края, краснодарский край": ("Priazovye (Krasnodar Azov Coast)", 46.30, 38.25),
    "приазовье, краснодарский край": ("Priazovye (Krasnodar Azov Coast)", 46.30, 38.25),
    "причерноморье краснодарский край": ("Prichernomorye (Krasnodar Black Sea Coast)", 44.55, 38.08),
    "причерноморье, краснодарский край": ("Prichernomorye (Krasnodar Black Sea Coast)", 44.55, 38.08),
    "елецкий район, липецкая область": ("Yeletsky District", 52.62, 38.50),
    "муниципальный округ раменское, московская область": ("Ramenskoye", 55.567, 38.230),
    "мосальский район, калужская область": ("Mosalsky District", 54.49, 34.98),
    "дубенский район, тульская область": ("Dubensky District", 54.15, 36.96),
    "административный округ троицк, москва": ("Troitsk (Moscow)", 55.485, 37.307),
    "курская область округ": ("Kursk Oblast", 51.73, 36.19),
    "долгоруковский район, липецкая область": ("Dolgorukovsky District", 52.32, 38.35),
    "становлянского муниципальный округ, липецкая область": ("Stanovlyansky District", 52.75, 38.35),
    "измалковского муниципальный округ, липецкая область": ("Izmalkovsky District", 52.68, 38.01),
    "данковский район, липецкая область": ("Dankovsky District", 53.25, 39.15),
    "тербунский район, липецкая область": ("Terbunsky District", 52.17, 38.28),
    "липецкой области, липецкая область": ("Lipetsk Oblast", 52.61, 39.59),
    "милославский район, рязанская область": ("Miloslavsky District", 53.58, 39.44),
    "захаровский район, рязанская область": ("Zakharovsky District", 54.39, 39.28),
}

OBLAST_CENTROIDS: dict[str, tuple[str, float, float]] = {
    "саратовская область": ("Saratov Oblast", 51.54, 46.01),
    "брянская область": ("Bryansk Oblast", 53.25, 34.37),
    "краснодарский край": ("Krasnodar Krai", 45.04, 38.98),
    "смоленская область": ("Smolensk Oblast", 54.78, 32.04),
    "липецкая область": ("Lipetsk Oblast", 52.61, 39.59),
    "воронежская область": ("Voronezh Oblast", 51.66, 39.20),
    "ростовская область": ("Rostov Oblast", 47.23, 39.72),
    "курская область": ("Kursk Oblast", 51.73, 36.19),
    "белгородская область": ("Belgorod Oblast", 50.60, 36.59),
    "калужская область": ("Kaluga Oblast", 54.51, 36.26),
    "тульская область": ("Tula Oblast", 54.19, 37.62),
    "рязанская область": ("Ryazan Oblast", 54.63, 39.74),
    "московская область": ("Moscow Oblast", 55.75, 37.62),
    "омская область": ("Omsk Oblast", 54.99, 73.37),
    "ивановская область": ("Ivanovo Oblast", 57.00, 40.97),
    "ярославская область": ("Yaroslavl Oblast", 57.63, 39.87),
    "республика дагестан": ("Republic of Dagestan", 42.98, 47.50),
    "республика адыгея": ("Republic of Adygea", 44.61, 40.10),
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Retroactively apply geocode_cache.json and curated Unicode-safe fixes to radar_history.db."
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Directory containing radar_history.db and geocode_cache.json (default: auto-resolved)",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional explicit path to radar_history.db (overrides --data-dir/radar_history.db)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview update counts without committing changes",
    )
    args = parser.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else resolve_data_dir()
    db_path = Path(args.db) if args.db else (data_dir / "radar_history.db")
    cache_path = data_dir / "geocode_cache.json"

    if not db_path.exists():
        raise SystemExit(f"ERROR: Database not found at {db_path}")

    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    cache_lower = {k.lower().strip(): v for k, v in cache.items()}

    conn = sqlite3.connect(db_path, timeout=30.0)
    cur = conn.cursor()

    unresolved_before = cur.execute(
        "SELECT COUNT(*) FROM radar_alerts_history WHERE lat IS NULL OR lon IS NULL"
    ).fetchone()[0]

    # Load all distinct nominatim_query values once so we match Unicode in Python
    # and run indexed exact-equality UPDATEs (fast + avoids SQLite ASCII-only LOWER()!)
    distinct_queries = [
        r[0]
        for r in cur.execute(
            "SELECT DISTINCT nominatim_query FROM radar_alerts_history WHERE nominatim_query IS NOT NULL"
        ).fetchall()
    ]

    updated_cache = 0
    updated_manual = 0
    updated_repeat = 0

    for raw_q in distinct_queries:
        norm = raw_q.strip().lower()

        # 1. Match valid geocode_cache.json entry (includes manual admin overrides)
        entry = cache_lower.get(norm)
        if isinstance(entry, dict) and "empty" not in entry and "lat" in entry and "lon" in entry:
            disp = entry.get("display_name", "")
            res_name = disp.split(",")[0].strip() if "," in disp else (entry.get("name") or raw_q)
            osm_id = str(entry.get("osm_id", ""))
            osm_type = str(entry.get("osm_type", ""))
            cur.execute(
                """
                UPDATE radar_alerts_history
                SET resolved_name = ?, osm_id = ?, osm_type = ?, lat = ?, lon = ?
                WHERE nominatim_query = ?
                  AND (lat IS NULL OR lon IS NULL OR COALESCE(osm_id, '') != ?)
                """,
                (res_name, osm_id, osm_type, float(entry["lat"]), float(entry["lon"]), raw_q, osm_id),
            )
            updated_cache += cur.rowcount
            continue

        # 2. Match curated top recurring unresolved polygons/corridors
        if norm in MANUAL_COORDS:
            res_name, lat, lon = MANUAL_COORDS[norm]
            cur.execute(
                """
                UPDATE radar_alerts_history
                SET resolved_name = ?, lat = ?, lon = ?
                WHERE nominatim_query = ? AND (lat IS NULL OR lon IS NULL)
                """,
                (res_name, lat, lon, raw_q),
            )
            updated_manual += cur.rowcount
            continue

        # 3. Recover "Повторно, <Region>" rows
        cleaned = re.sub(r"^повторно[\s,:-]*", "", norm, flags=re.IGNORECASE).strip()
        if cleaned and cleaned != norm:
            c_entry = cache_lower.get(cleaned)
            if isinstance(c_entry, dict) and "empty" not in c_entry and "lat" in c_entry and "lon" in c_entry:
                cur.execute(
                    "UPDATE radar_alerts_history SET resolved_name=?, lat=?, lon=? WHERE nominatim_query=? AND lat IS NULL",
                    (c_entry.get("name") or cleaned, float(c_entry["lat"]), float(c_entry["lon"]), raw_q),
                )
                updated_repeat += cur.rowcount
            elif cleaned in OBLAST_CENTROIDS:
                rname, lat, lon = OBLAST_CENTROIDS[cleaned]
                cur.execute(
                    "UPDATE radar_alerts_history SET resolved_name=?, lat=?, lon=? WHERE nominatim_query=? AND lat IS NULL",
                    (rname, lat, lon, raw_q),
                )
                updated_repeat += cur.rowcount

    if args.dry_run:
        remaining = cur.execute(
            "SELECT COUNT(*) FROM radar_alerts_history WHERE lat IS NULL OR lon IS NULL"
        ).fetchone()[0]
        conn.rollback()
        print(
            f"[DRY-RUN] Would update | cache={updated_cache:,}, manual={updated_manual:,}, "
            f"repeat={updated_repeat:,} | unresolved: {unresolved_before:,} -> {remaining:,}"
        )
    else:
        conn.commit()
        remaining = cur.execute(
            "SELECT COUNT(*) FROM radar_alerts_history WHERE lat IS NULL OR lon IS NULL"
        ).fetchone()[0]
        print(
            f"Backfill complete | cache={updated_cache:,}, manual={updated_manual:,}, "
            f"repeat={updated_repeat:,} | unresolved: {unresolved_before:,} -> {remaining:,}"
        )

    conn.close()


if __name__ == "__main__":
    main()
