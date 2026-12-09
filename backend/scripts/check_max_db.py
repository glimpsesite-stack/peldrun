# backend/scripts/check_max_db.py

"""Diagnostic: inspect connector_packages and try to parse MAX manifest."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path


DB_PATH = Path(r"D:\AI\peldrun\storage\automation.db")
MANIFEST_PATH = Path(
    r"D:\AI\peldrun\backend\omweb\automation\connectors\bundled\max\manifest.json"
)


def main() -> int:
    print("=" * 70)
    print("1. MANIFEST ON DISK")
    print("=" * 70)
    if not MANIFEST_PATH.exists():
        print(f"ERROR: {MANIFEST_PATH} does not exist")
        return 1
    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        print(f"  Parsed OK. Keys: {sorted(manifest.keys())}")
        print(f"  id: {manifest.get('id')}")
        print(f"  version: {manifest.get('version')}")
        print(f"  runtime.entry_point: {manifest.get('runtime', {}).get('entry_point')}")
        print(f"  api_contract: {manifest.get('api_contract')}")
    except Exception as exc:
        print(f"ERROR parsing manifest: {exc}")
        return 1

    print()
    print("=" * 70)
    print("2. connector_packages SCHEMA")
    print("=" * 70)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    cols = conn.execute("PRAGMA table_info(connector_packages)").fetchall()
    for c in cols:
        print(
            f"  {c['name']:30s} {c['type']:20s} "
            f"notnull={c['notnull']} default={c['dflt_value']}"
        )

    print()
    print("=" * 70)
    print("3. EXISTING ROWS")
    print("=" * 70)
    rows = conn.execute("SELECT * FROM connector_packages").fetchall()
    print(f"  Total: {len(rows)}")
    for r in rows:
        d = dict(r)
        # Truncate manifest_json for readability
        mj = d.get("manifest_json") or ""
        manifest_id = None
        try:
            if mj:
                manifest_id = json.loads(mj).get("id")
        except Exception:
            pass
        print(
            f"  - package_key={d.get('package_key')!r} "
            f"version={d.get('version')!r} "
            f"status={d.get('status')!r} "
            f"source={d.get('source')!r} "
            f"manifest_id={manifest_id!r}"
        )

    print()
    print("=" * 70)
    print("4. TELEGRAM ROW (reference for INSERT)")
    print("=" * 70)
    tg = conn.execute(
        "SELECT * FROM connector_packages WHERE package_key = 'telegram'"
    ).fetchone()
    if tg:
        d = dict(tg)
        for k, v in d.items():
            if k == "manifest_json":
                print(f"  {k}: <{len(v)} chars>")
            else:
                print(f"  {k}: {v!r}")
    else:
        print("  telegram row not found (unexpected)")

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
