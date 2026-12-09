# backend/scripts/debug_max_poll.py

"""Standalone diagnostic for MAX polling."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, r"D:\AI\peldrun\backend")

from omweb.automation.connectors.bundled.max.connector import MaxConnector
from omweb.config import STORAGE_ROOT

async def main():
    print("=== MAX Polling Diagnostic ===\n")

    # 1. مسار الشهادة
    ca_path = str(Path(STORAGE_ROOT) / "certs" / "russian_trusted_root_ca.crt")
    print(f"CA Path: {ca_path}")
    print(f"CA Exists: {Path(ca_path).is_file()}\n")

    # 2. طلب التوكن
    token = input("Enter your MAX access token: ").strip()
    if not token:
        print("No token provided.")
        return

    # 3. تهيئة الـ Connector
    connector = MaxConnector()
    config = {
        "access_token": token,
        "mode": "polling",
        "polling_interval_seconds": 1,  # use short timeout for test
    }

    print("Initializing connector...")
    try:
        await connector.initialize(config)
        print("✅ Initialize successful.")
    except Exception as e:
        print(f"❌ Initialize failed: {e}")
        return

    # 4. فحص الاتصال
    print("\nChecking health (getMe)...")
    health = await connector.health()
    print(f"Health: {health}")
    if not health.get("ok"):
        print("Health check failed, aborting.")
        await connector.shutdown()
        return

    # 5. استدعاء fetch_inbound عدة مرات لمدة 15 ثانية
    print("\nPolling for 15 seconds... Send a message on MAX NOW.")
    for i in range(5):
        print(f"\n--- Poll {i+1} ---")
        try:
            response = await connector.fetch_inbound({"limit": 10})
            print(f"Response: {response}")

            # نطبع الرسائل إن وجدت
            messages = response.get("messages", [])
            if messages:
                print(f"✅✅✅ Received {len(messages)} message(s)! ✅✅✅")
                for msg in messages:
                    print(f"  -> {msg}")
        except Exception as e:
            print(f"❌ Exception during fetch: {e}")

        await asyncio.sleep(3)

    await connector.shutdown()
    print("\nDone.")

if __name__ == "__main__":
    asyncio.run(main())
