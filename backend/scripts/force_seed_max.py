# backend/scripts/force_seed_max.py

"""Force-seed MAX into connector_packages AND mirror to storage.

Bypasses both ``_ensure_bundled_mirrored`` (which skips when a
stale dest manifest exists) and ``bootstrap_bundled_packages``
(which reads from storage only).

Steps:
  1. Read manifest from SOURCE tree (backend/.../bundled/max/).
  2. Compute source_hash.
  3. Copy the ENTIRE max/ directory to storage/connector-packages/bundled/max/
     (always overwrite — source is authoritative).
  4. Insert/update the connector_packages row.
  5. Verify.

Idempotent: safe to run multiple times.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path


DB_PATH = Path(r"D:\AI\peldrun\storage\automation.db")
SOURCE_DIR = Path(
    r"D:\AI\peldrun\backend\omweb\automation\connectors\bundled\max"
)
STORAGE_ROOT = Path(r"D:\AI\peldrun\storage\connector-packages")
STORAGE_DEST = STORAGE_ROOT / "bundled" / "max"


def _now_iso() -> str:
    return (
        datetime.now(tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def main() -> int:
    print("=" * 70)
    print("STEP 1: Read manifest from SOURCE")
    print("=" * 70)
    src_manifest = SOURCE_DIR / "manifest.json"
    if not src_manifest.is_file():
        print(f"ERROR: {src_manifest} not found")
        return 1
    raw_bytes = src_manifest.read_bytes()
    source_hash = hashlib.sha256(raw_bytes).hexdigest()
    print(f"  Source manifest: {src_manifest}")
    print(f"  Source hash:     {source_hash}")

    try:
        manifest = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        print(f"ERROR parsing manifest: {exc}")
        return 1
    package_key = manifest.get("id") or "max"
    version = manifest.get("version") or "1.0.0"
    name = manifest.get("name") or "MAX (max.ru)"
    print(f"  package_key: {package_key}")
    print(f"  version:     {version}")

    print()
    print("=" * 70)
    print("STEP 2: Mirror SOURCE -> STORAGE")
    print("=" * 70)
    print(f"  Source: {SOURCE_DIR}")
    print(f"  Dest:   {STORAGE_DEST}")
    try:
        STORAGE_DEST.parent.mkdir(parents=True, exist_ok=True)
        if STORAGE_DEST.exists():
            print(f"  [EXISTS] Removing existing dest to refresh.")
            shutil.rmtree(STORAGE_DEST)
        shutil.copytree(SOURCE_DIR, STORAGE_DEST)
        print(f"  [COPIED] {len(list(STORAGE_DEST.iterdir()))} files/dirs")
    except Exception as exc:
        print(f"ERROR copying: {exc}")
        return 1

    # Verify mirror
    mirrored_manifest = STORAGE_DEST / "manifest.json"
    if not mirrored_manifest.is_file():
        print(f"ERROR: {mirrored_manifest} not found after copy")
        return 1
    if mirrored_manifest.read_bytes() != raw_bytes:
        print("ERROR: mirrored manifest differs from source")
        return 1
    print(f"  [VERIFY] Mirrored manifest matches source")

    print()
    print("=" * 70)
    print("STEP 3: Insert/update connector_packages")
    print("=" * 70)
    manifest_json = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True
    )
    now_iso = _now_iso()

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    existing = conn.execute(
        "SELECT id, source_hash FROM connector_packages "
        "WHERE package_key = ? AND version = ?",
        (package_key, version),
    ).fetchone()

    if existing:
        print(
            f"  [UPDATE] {package_key}@{version} exists "
            f"(id={existing['id'][:8]}...)"
        )
        print(f"  Old hash: {existing['source_hash']}")
        print(f"  New hash: {source_hash}")
        conn.execute(
            "UPDATE connector_packages SET "
            "  name = ?, manifest_json = ?, "
            "  source = 'bundled', source_hash = ?, "
            "  status = 'active', updated_at = ? "
            "WHERE id = ?",
            (
                name,
                manifest_json,
                source_hash,
                now_iso,
                existing["id"],
            ),
        )
    else:
        print(f"  [INSERT] {package_key}@{version} is new")
        new_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO connector_packages ("
            "  id, package_key, version, name, manifest_json, "
            "  source, source_hash, status, "
            "  created_at, updated_at, approved_permissions_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_id,
                package_key,
                version,
                name,
                manifest_json,
                "bundled",
                source_hash,
                "active",
                now_iso,
                now_iso,
                None,
            ),
        )
        print(f"  [INSERT] id={new_id}")

    conn.commit()

    print()
    print("=" * 70)
    print("STEP 4: Verify")
    print("=" * 70)
    rows = conn.execute(
        "SELECT package_key, version, name, status, source, "
        "source_hash FROM connector_packages "
        "ORDER BY package_key"
    ).fetchall()
    for r in rows:
        d = dict(r)
        short_hash = (d["source_hash"] or "")[:16]
        print(
            f"  {d['package_key']}@{d['version']} | "
            f"{d['name']} | {d['status']} | "
            f"{d['source']} | {short_hash}..."
        )
    print(f"\n  Total: {len(rows)} row(s)")

    conn.close()

    print()
    print("=" * 70)
    print("DONE")
    print("=" * 70)
    print()
    print("Next: restart backend and verify:")
    print("  PS D:\\AI\\peldrun> .\\start-backend")
    print()
    print("  Then in another terminal:")
    print(
        "  PS D:\\AI\\peldrun> (Invoke-RestMethod "
        "http://localhost:8088/api/automation/v1/connectors)"
        ".items | Format-Table"
    )
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
