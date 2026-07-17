"""Entrypoint: init DB (seed on first boot), start the Telegram bot."""

import logging

from .agent import StoreAgent
from .env import load_env
from .store.db import get_db
from .store.seed import seed_if_empty
from .telegram_bot import build_application

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("main")


def main() -> None:
    load_env()
    seeded = seed_if_empty(get_db())
    if seeded:
        log.info("seeded %d products", seeded)
    agent = StoreAgent()
    app = build_application(agent)
    log.info("starting long polling")
    app.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
