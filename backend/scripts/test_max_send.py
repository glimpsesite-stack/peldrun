import asyncio
import sys
from pathlib import Path
sys.path.insert(0, r"D:\AI\peldrun\backend")
from omweb.automation.connectors.bundled.max.max_api_client import MaxApiClient
from omweb.config import STORAGE_ROOT

async def main():
    ca_path = str(Path(STORAGE_ROOT) / "certs" / "russian_trusted_root_ca.crt")
    token = input("Token: ").strip()

    # القيم من رسالتك
    chat_id = 1039719557
    user_id = 415285629

    client = MaxApiClient(access_token=token, ca_bundle_path=ca_path)

    print(f"\n1. Trying with user_id={user_id}...")
    try:
        # نحاول الإرسال باستخدام user_id
        payload = {"user_id": user_id, "text": "Test user_id"}
        res = await client._request("POST", "/messages", json=payload)
        print("✅ SUCCESS with user_id:", res)
    except Exception as e:
        print("❌ FAILED with user_id:", e)

    print(f"\n2. Trying with chat_id={chat_id}...")
    try:
        # نحاول الإرسال باستخدام chat_id
        payload = {"chat_id": chat_id, "text": "Test chat_id"}
        res = await client._request("POST", "/messages", json=payload)
        print("✅ SUCCESS with chat_id:", res)
    except Exception as e:
        print("❌ FAILED with chat_id:", e)

    await client.close()

if __name__ == "__main__":
    asyncio.run(main())
