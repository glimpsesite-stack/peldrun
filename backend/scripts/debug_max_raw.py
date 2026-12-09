# backend/scripts/debug_max_raw.py
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, r"D:\AI\peldrun\backend")

from omweb.automation.connectors.bundled.max.max_api_client import MaxApiClient
from omweb.config import STORAGE_ROOT

async def main():
    print("=== MAX Raw API Response ===")
    ca_path = str(Path(STORAGE_ROOT) / "certs" / "russian_trusted_root_ca.crt")
    token = input("Token: ").strip()

    client = MaxApiClient(access_token=token, ca_bundle_path=ca_path)

    try:
        print("\nFetching raw updates... (Send a message on MAX NOW)")
        # نطلب التحديثات بدون فلترة
        response = await client.get_updates(marker=None, timeout_seconds=5, limit=5)
        print("\n--- RAW RESPONSE ---")
        print(json.dumps(response, indent=2, ensure_ascii=False))
        print("--------------------")
    except Exception as e:
        print("Error:", e)
    finally:
        await client.close()

if __name__ == "__main__":
    asyncio.run(main())
