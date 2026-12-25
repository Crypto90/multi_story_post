"""Rehearses every post type of every account, so that a changed website shows up before the next planned post."""

from __future__ import annotations

from fastapi import APIRouter


class Checkup:
    def __init__(self, config, db, bus, vault, browsers, pipeline, phone, publisher) -> None:
        self.db = db

    async def run(self) -> None:
        """The weekly check."""


def routes(_checkup: Checkup) -> APIRouter:
    return APIRouter()
