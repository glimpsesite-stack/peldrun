# backend/scripts/trigger_and_verify.py

"""Create a run on the latest workflow, then verify outbox population.

Usage:
    cd D:\\AI\\peldrun\\backend
    .\\.venv\\Scripts\\Activate.ps1
    python scripts\\trigger_and_verify.py
"""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.request
import uuid
from pathlib import Path


BASE = "http://localhost:8088"
DB_PATH = Path(r"D:\AI\peldrun\storage\automation.db")
AUTO_ID = "01a24c61-0b63-7541-a072-2dffeed7a332"


def _post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"{BASE}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _get(path: str) -> dict:
    with urllib.request.urlopen(f"{BASE}{path}", timeout=10) as resp:
        return json.loads(resp.read())


def main() -> int:
    print("=" * 70)
    print("  Trigger + Verify V2 telegram.sendMessage")
    print("=" * 70)

    # 1. Check readyz
    try:
        ready = _get("/api/automation/v1/readyz")
        print(f"\n[1] readyz OK: {ready}")
    except Exception as e:
        print(f"\n[1] readyz FAILED: {e}")
        return 1

    # 2. Check automation
    auto = _get(f"/api/automation/v1/automations/{AUTO_ID}")
    print(f"\n[2] automation: {auto.get('name')}  v={auto.get('workflow_version')}")

    # 3. Check current graph
    try:
        graph = _get(f"/api/automation/v2/workflows/{AUTO_ID}/graph")
        print(f"\n[3] current graph:")
        print(f"    version = {graph.get('version')}")
        print(f"    nodes:")
        for n in graph.get("nodes", []):
            print(f"      · {n['id']}  ({n['type_id']})")
        print(f"    edges:")
        for e in graph.get("edges", []):
            print(f"      · {e['source']}.{e['source_handle']} → "
                  f"{e['target']}.{e['target_handle']}")
    except Exception as e:
        print(f"\n[3] graph load FAILED: {e}")
        return 1

    # 4. Create run
    idem = f"diag-{uuid.uuid4().hex[:12]}"
    print(f"\n[4] creating run (idempotency_key = {idem})")

    try:
        run_resp = _post(
            "/api/automation/v1/runs",
            {
                "automation_id": AUTO_ID,
                "input_payload": {
                    "text": "DIAGNOSTIC TEST",
                    "first_name": "Diag",
                    "chat_id": "679629322",
                },
                "idempotency_key": idem,
            },
        )
    except Exception as e:
        print(f"    FAILED: {e}")
        return 1

    run_id = run_resp.get("run_id") or run_resp.get("id")
    print(f"    run_id = {run_id}")

    # 5. Wait for execution
    print(f"\n[5] waiting 15s for execution...")
    time.sleep(15)

    # 6. Inspect DB
    print(f"\n[6] DB state for run {run_id}")
    c = sqlite3.connect(str(DB_PATH))
    cur = c.cursor()
    try:
        run_row = cur.execute(
            "SELECT workflow_version, status FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        if run_row:
            print(f"    run.workflow_version = {run_row[0]}")
            print(f"    run.status = {run_row[1]}")
        else:
            print("    !! run not found in DB")

        st = cur.execute(
            "SELECT state_json FROM run_graph_states WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if st and st[0]:
            state = json.loads(st[0])
            print(f"    lifecycle = {state.get('lifecycle')}")
            for nid, ns in state.get("node_states", {}).items():
                out = ns.get("output")
                out_str = json.dumps(out)[:150] if out else "null"
                print(f"      · {nid}: {ns.get('status')}  out={out_str}")
                if ns.get("error"):
                    print(f"        ERROR: {json.dumps(ns['error'])[:200]}")
        else:
            print("    !! no state row")

        obs = cur.execute(
            "SELECT id, status, attempts, last_error_json "
            "FROM outbox WHERE run_id = ?",
            (run_id,),
        ).fetchall()
        print(f"    outbox entries: {len(obs)}")
        for oid, ost, att, err in obs:
            print(f"      · {oid}  status={ost}  attempts={att}")
            if err:
                print(f"        err = {err[:200]}")
    finally:
        c.close()

    # 7. Deliveries endpoint check
    print(f"\n[7] /api/automation/v1/deliveries endpoint")
    try:
        deliv = _get("/api/automation/v1/deliveries?status=all&limit=20")
        print(f"    count = {deliv.get('count', 0)}")
        for item in deliv.get("items", []):
            print(f"      · {item.get('id', '?')[:16]}...  "
                  f"status={item.get('status')}  "
                  f"run={str(item.get('run_id', ''))[:16]}...")
    except Exception as e:
        print(f"    FAILED: {e}")

    print("\n" + "=" * 70)
    print("  Done")
    print("=" * 70)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
