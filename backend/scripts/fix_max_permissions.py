# backend/scripts/fix_max_permissions.py

"""Fix the approved_permissions_json column for the MAX package.

The MAX row was inserted by force_seed_max.py without
approved_permissions -- the supervisor then refused to start
the connector with "requires permissions the operator has not
granted: ['network']".

This script reads the manifest, extracts its declared
permissions, and writes them to approved_permissions_json.
Idempotent: running twice is a no-op.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


DB_PATH = Path(r"D:\AI\peldrun\storage\automation.db")
MANIFEST_PATH = Path(
    r"D:\AI\peldrun\backend\omweb\automation\connectors\bundled\max\manifest.json"
)


def _now_iso() -> str:
    return (
        datetime.now(tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def main() -> int:
    if not MANIFEST_PATH.is_file():
        print(f"ERROR: {MANIFEST_PATH} not found")
        return 1

    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"ERROR parsing manifest: {exc}")
        return 1

    raw_perms = manifest.get("permissions") or {}
    if not isinstance(raw_perms, dict):
        print(f"ERROR: manifest.permissions is not a dict")
        return 1

    # Normalize to a boolean map (matching what telegram has)
    approved: dict[str, bool] = {}
    for key, value in raw_perms.items():
        approved[str(key)] = bool(value)

    print("=" * 70)
    print("STEP 1: Permissions from manifest")
    print("=" * 70)
    for key, val in approved.items():
        print(f"  {key}: {val}")

    if not approved:
        print("  (no permissions declared)")

    print()
    print("=" * 70)
    print("STEP 2: Update connector_packages row")
    print("=" * 70)

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    row = conn.execute(
        "SELECT id, package_key, approved_permissions_json "
        "FROM connector_packages WHERE package_key = 'max'"
    ).fetchone()

    if row is None:
        print("ERROR: max package not found in DB. "
              "Run force_seed_max.py first.")
        conn.close()
        return 1

    old_value = row["approved_permissions_json"]
    new_value = json.dumps(approved, sort_keys=True)
    print(f"  Before: {old_value!r}")
    print(f"  After:  {new_value!r}")

    now_iso = _now_iso()
    conn.execute(
        "UPDATE connector_packages SET "
        "  approved_permissions_json = ?, updated_at = ? "
        "WHERE id = ?",
        (new_value, now_iso, row["id"]),
    )
    conn.commit()

    print()
    print("=" * 70)
    print("STEP 3: Verify")
    print("=" * 70)
    verify = conn.execute(
        "SELECT package_key, approved_permissions_json "
        "FROM connector_packages "
        "WHERE package_key IN ('telegram', 'max', 'email-imap') "
        "ORDER BY package_key"
    ).fetchall()
    for r in verify:
        print(
            f"  {r['package_key']:12s} | "
            f"{r['approved_permissions_json']}"
        )

    conn.close()

    print()
    print("=" * 70)
    print("DONE")
    print("=" * 70)
    print()
    print("Next steps:")
    print("  1. Restart backend:  .\\start-backend")
    print("  2. In UI: try Start again")
    return 0


if __name__ == "__main__":
    sys.exit(main())
