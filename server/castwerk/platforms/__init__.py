"""All platforms Castwerk knows. To add one, write a module with a DRIVER and list it here."""

from __future__ import annotations

from importlib import import_module

from .base import Driver

MODULES = (
    "instagram", "tiktok", "youtube", "x", "facebook", "threads", "reddit", "kofi", "twitch", "discord",
    "telegram", "bluesky", "mastodon", "linkedin", "pinterest", "snapchat",
)

DRIVERS: dict[str, Driver] = {}
for _name in MODULES:
    _driver: Driver = import_module(f"{__name__}.{_name}").DRIVER
    DRIVERS[_driver.platform.key] = _driver
