"""Entry point:  python main.py"""
from __future__ import annotations

import logging

from bot import BGMIBot
from config import load_settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    settings = load_settings()
    bot = BGMIBot(settings)
    bot.run(settings.discord_token, log_handler=None)  # we configured logging ourselves


if __name__ == "__main__":
    main()
