"""Runtime configuration. Everything lives below one data directory."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass
class Config:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("CASTWERK_DATA", "./data")).resolve())
    web_dir: Path = field(default_factory=lambda: Path(os.environ.get("CASTWERK_WEB", "./web/dist")).resolve())
    password: str = field(default_factory=lambda: os.environ.get("CASTWERK_PASSWORD", ""))
    secure_cookie: bool = field(default_factory=lambda: os.environ.get("CASTWERK_HTTPS", "") in ("1", "true", "yes"))
    chromium: str = field(default_factory=lambda: os.environ.get("CASTWERK_CHROMIUM", ""))
    sandbox: str = field(default_factory=lambda: os.environ.get("CASTWERK_SANDBOX", "auto"))
    max_browsers: int = field(default_factory=lambda: max(1, _int("CASTWERK_MAX_BROWSERS", 2)))
    max_upload_mb: int = field(default_factory=lambda: _int("CASTWERK_MAX_UPLOAD_MB", 4096))
    adb: str = field(default_factory=lambda: os.environ.get("CASTWERK_ADB", "adb"))

    def __post_init__(self) -> None:
        for path in (self.media_dir, self.cache_dir, self.profiles_dir, self.shots_dir, self.run_dir):
            path.mkdir(parents=True, exist_ok=True)
        try:
            self.data_dir.chmod(0o700)
        except OSError:
            pass  # bind mounts on some hosts refuse chmod

    @property
    def db_path(self) -> Path:
        return self.data_dir / "castwerk.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def profiles_dir(self) -> Path:
        return self.data_dir / "profiles"

    @property
    def shots_dir(self) -> Path:
        return self.data_dir / "screenshots"

    @property
    def run_dir(self) -> Path:
        return self.data_dir / "run"
