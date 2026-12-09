# backend/scripts/test_max_token.py
import asyncio
import sys

sys.path.insert(0, r"D:\AI\peldrun\backend")

from omweb.automation.connectors.bundled.max.max_api_client import MaxApiClient

async def main():
    token = input("f9LHodD0cOJ2el_vqgQjwGMUfkm3htyK1idAz5zVR23IHQBJTNdUBSjAbpcRQcBm343-GUKMh-H8qmdK9p2L").strip()
    if not token:
        print("No token provided.")
        return

    client = MaxApiClient(access_token=token)
    try:
        me = await client.get_me()
        print("\nSUCCESS! The token is valid.")
        print("Bot info:", me)
    except Exception as exc:
        print("\nFAILED:", exc)
    finally:
        await client.close()

if __name__ == "__main__":
    asyncio.run(main())
