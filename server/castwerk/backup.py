"""Backup and restore of the whole installation as one encrypted file."""

from __future__ import annotations

from fastapi import APIRouter


def finish_restore(_config) -> None:
    """Put a restored backup in place. Runs at the start, before the database is opened."""


def routes(_config, _db, _publisher, _browsers, _signed_in, _local_name) -> APIRouter:
    return APIRouter()
