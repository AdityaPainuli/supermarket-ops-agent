"""Local REPL harness — drive the agent without Telegram.

    DB_PATH=dev.db .venv/bin/python -m src.cli
Commands: /new resets the session, /quit exits.
"""

import asyncio
import logging

from .agent import StoreAgent
from .env import load_env
from .store.db import get_db
from .store.seed import seed_if_empty


async def main():
    logging.basicConfig(level=logging.WARNING)
    load_env()
    seeded = seed_if_empty(get_db())
    if seeded:
        print(f"[seeded {seeded} products]")
    agent = StoreAgent()
    print("kirana agent — type messages ( /new , /quit )")
    try:
        while True:
            try:
                line = input("owner> ").strip()
            except EOFError:
                break
            if not line:
                continue
            if line == "/quit":
                break
            if line == "/new":
                await agent.reset("local")
                print("[new chat — memory of the store persists]")
                continue
            reply, files = await agent.turn("local", line)
            print(f"agent> {reply}")
            for f in files:
                print(f"[artifact: {f}]")
    finally:
        await agent.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
