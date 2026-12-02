# SPDX-License-Identifier: Apache-2.0
import logging
import os

from . import config as C
from .core import Bot, load_secrets
from .store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
secrets = load_secrets()
Bot(secrets["LLM_KEY"], Store(os.path.join(C.DATA_DIR, "bot.db"))).run(secrets["DISCORD_TOKEN"], log_handler=None)
