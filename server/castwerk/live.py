"""Publishes prepared posts when the stream starts."""

from __future__ import annotations

from fastapi import APIRouter


class Watcher:
    def __init__(self, db, bus, vault, publisher) -> None:
        self.db = db

    async def run(self) -> None:
        """Look every minute whether the stream has started."""


def routes(_watcher: Watcher) -> APIRouter:
    return APIRouter()
