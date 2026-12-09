# backend/scripts/delete_max_row.py

"""Delete the MAX package row from connector_packages.

Used only for testing the auto-bootstrap path: after deleting
this row (and the storage/connector-packages/ directory), a
backend restart must recreate BOTH from the source tree.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


DB_PATH = Path(r"D:\AI\peldrun\storage\automation.db")


def main() -> int:
    if not DB_PATH.exists():
        print(f"ERROR: {DB_PATH} not found")
        return 1

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    # Show before
    print("Before:")
    rows = conn.execute(
        "SELECT package_key, version FROM connector_packages "
        "ORDER BY package_key"
    ).fetchall()
    for r in rows:
        print(f"  {r['package_key']}@{r['version']}")
    print(f"  Total: {len(rows)}")

    # Delete MAX only
    cur = conn.execute(
        "DELETE FROM connector_packages WHERE package_key = 'max'"
    )
    conn.commit()
    deleted = cur.rowcount

    # Show after
    print(f"\nDeleted {deleted} row(s) with package_key='max'")
    print("\nAfter:")
    rows = conn.execute(
        "SELECT package_key, version FROM connector_packages "
        "ORDER BY package_key"
    ).fetchall()
    for r in rows:
        print(f"  {r['package_key']}@{r['version']}")
    print(f"  Total: {len(rows)}")

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
