# backend/scripts/diag_telegram.py

"""Diagnostic script for the V2 telegram.sendMessage bug report.

Runs three checks:
  1. Inspects the current graph (nodes, edges, credentials).
  2. Inspects the last 5 runs (state + outbox entries).
  3. Prints outbox status summary.

Usage:
    cd D:\\AI\\peldrun\\backend
    .\\.venv\\Scripts\\Activate.ps1
    python scripts\\diag_telegram.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path


DB_PATH = Path(r"D:\AI\peldrun\storage\automation.db")
AUTO_ID = "01a24c61-0b63-7541-a072-2dffeed7a332"


def _sep(title: str) -> None:
    print()
    print("=" * 70)
    print(f"  {title}")
    print("=" * 70)


def main() -> int:
    if not DB_PATH.exists():
        print(f"ERROR: DB not found at {DB_PATH}")
        return 1

    c = sqlite3.connect(str(DB_PATH))
    cur = c.cursor()

    try:
        # ─── 1. Automation state ────────────────────────────────
        _sep("1. Automation current state")
        row = cur.execute(
            "SELECT name, workflow_version FROM automations WHERE id = ?",
            (AUTO_ID,),
        ).fetchone()
        if row is None:
            print(f"ERROR: automation {AUTO_ID} not found")
            return 1
        print(f"  name = {row[0]!r}")
        print(f"  workflow_version = {row[1]}")

        # ─── 2. Current graph content ───────────────────────────
        _sep("2. Current workflow graph")
        def_row = cur.execute(
            "SELECT id FROM workflow_definitions WHERE automation_id = ?",
            (AUTO_ID,),
        ).fetchone()
        if def_row is None:
            print("ERROR: no workflow definition")
            return 1

        def_id = def_row[0]
        wv = cur.execute(
            "SELECT MAX(version) FROM workflow_versions WHERE definition_id = ?",
            (def_id,),
        ).fetchone()[0]
        print(f"  definition_id = {def_id}")
        print(f"  latest version = {wv}")

        v_id = cur.execute(
            "SELECT id FROM workflow_versions WHERE definition_id = ? AND version = ?",
            (def_id, wv),
        ).fetchone()[0]
        print(f"  version row id = {v_id}")

        print()
        print("  NODES:")
        nodes = cur.execute(
            "SELECT node_id, type_id, parameters_json, credential_refs_json "
            "FROM workflow_nodes WHERE workflow_version_id = ? "
            "ORDER BY order_index",
            (v_id,),
        ).fetchall()
        for nid, type_id, params, creds in nodes:
            print(f"    • {nid}  ({type_id})")
            print(f"        params = {params[:200] if params else '{}'}")
            print(f"        creds  = {creds}")

        print()
        print("  EDGES:")
        edges = cur.execute(
            "SELECT source_node_id, source_handle, target_node_id, target_handle "
            "FROM workflow_edges WHERE workflow_version_id = ? "
            "ORDER BY order_index",
            (v_id,),
        ).fetchall()
        for src, sh, tgt, th in edges:
            print(f"    • {src}.{sh} → {tgt}.{th}")

        # ─── 3. Recent runs ─────────────────────────────────────
        _sep("3. Last 5 runs (detailed)")
        runs = cur.execute(
            "SELECT id, workflow_version, status, created_at "
            "FROM runs WHERE automation_id = ? "
            "ORDER BY created_at DESC LIMIT 5",
            (AUTO_ID,),
        ).fetchall()

        if not runs:
            print("  (no runs)")
        for run_id, rv, status, created in runs:
            print()
            print(f"  RUN {run_id}")
            print(f"      version={rv}  status={status}  at={created}")

            st = cur.execute(
                "SELECT state_json FROM run_graph_states WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if st and st[0]:
                state = json.loads(st[0])
                print(f"      lifecycle = {state.get('lifecycle')}")
                for nid, ns in state.get("node_states", {}).items():
                    node_status = ns.get("status")
                    out = ns.get("output")
                    out_str = (
                        json.dumps(out)[:120]
                        if out is not None
                        else "null"
                    )
                    print(f"        · {nid}: {node_status}  out={out_str}")
                    if ns.get("error"):
                        print(f"          ERROR: {json.dumps(ns['error'])[:150]}")
            else:
                print("      !! no state row")

            obs = cur.execute(
                "SELECT id, status, attempts, last_error_json "
                "FROM outbox WHERE run_id = ?",
                (run_id,),
            ).fetchall()
            if obs:
                print(f"      OUTBOX entries ({len(obs)}):")
                for oid, ost, att, err in obs:
                    print(f"        · {oid}  status={ost} attempts={att}")
                    if err:
                        print(f"          err = {err[:150]}")
            else:
                print("      OUTBOX: (none)")

        # ─── 4. Outbox summary ─────────────────────────────────
        _sep("4. Outbox summary (all statuses)")
        total = cur.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
        print(f"  Total: {total}")
        for status, cnt in cur.execute(
            "SELECT status, COUNT(*) FROM outbox GROUP BY status"
        ):
            print(f"    • {status}: {cnt}")

        # ─── 5. Latest 10 outbox entries ────────────────────────
        _sep("5. Latest 10 outbox entries")
        entries = cur.execute(
            "SELECT id, run_id, status, attempts, last_error_json, created_at "
            "FROM outbox ORDER BY created_at DESC LIMIT 10"
        ).fetchall()
        for oid, rid, status, att, err, created in entries:
            print(f"  {created}  {oid[:20]}...  run={rid[:20]}...")
            print(f"      status={status}  attempts={att}")
            if err:
                print(f"      err = {err[:200]}")

    finally:
        c.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
