"""Twitch stories. Twitch offers them only in its phone app, so they go through a connected Android device."""

from __future__ import annotations

from ..media import MediaRule
from ..selector_table import selectors
from .base import Driver, Job, Platform, PostType, Result

PLATFORM = Platform(
    key="twitch",
    name="Twitch",
    color="#9146ff",
    method="phone",
    risk="medium",
    risk_note=(
        "Stories exist only in the phone app of Twitch, and its terms do not allow automated access. In assist mode"
        " Castwerk puts the file on your phone, opens the app, and you post it. Automatic mode is at your own risk."
    ),
    setup_help=(
        "Connect the phone or BlueStacks under Settings, install the Twitch app there and sign in."
        " One device holds one Twitch account. For a second account, give it its own phone on its card."
    ),
    default_mode="assist",
    daily_limit=3,
    min_gap_minutes=60,
    types=(
        PostType(
            key="story",
            label="Story",
            alt_text="",
            # Twitch names no file size. 100 MB is plenty for a minute and still quick to copy over Wi-Fi.
            rule=MediaRule(
                min_count=1, max_count=1, min_aspect=9 / 16, max_aspect=9 / 16, target_aspect=9 / 16, max_width=1080, video_mb=100, max_seconds=60,
            ),
            note=(
                "Twitch lets affiliates and partners post stories after a stream of at least 45 minutes in the last 30 days."
                " Since October 2026 clips have their own place, the Stream Recaps, and reports differ on what is left of"
                " stories. If your app no longer offers them, this post type cannot work."
            ),
        ),
    ),
)


async def publish(job: Job) -> Result:
    return await job.phone.publish_story(job, selectors(job.config, "twitch")["story_app"])


DRIVER = Driver(PLATFORM, publish)
