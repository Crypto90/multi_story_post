"""Where things are on each website.

Websites change more often than programs. All selectors therefore live in one data file, and a file called
``selectors.json`` in the data directory can override single entries without a new version of Castwerk.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

from .config import Config

LOG = logging.getLogger("castwerk")
FILES = Path(__file__).parent / "platforms" / "selectors"


@lru_cache
def _builtin(platform: str) -> dict:
    path = FILES / f"{platform}.json"
    return json.loads(path.read_text()) if path.exists() else {}


def selectors(config: Config, platform: str) -> dict:
    table = dict(_builtin(platform))
    override = config.data_dir / "selectors.json"
    if override.exists():
        try:
            table.update(json.loads(override.read_text()).get(platform, {}))
        except (ValueError, AttributeError) as error:
            LOG.warning("selectors.json is ignored: %s", error)
    return table
