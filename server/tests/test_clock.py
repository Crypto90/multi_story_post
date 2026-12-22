from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from castwerk import clock

BERLIN = "Europe/Berlin"


def local(text: str, tz: str = BERLIN) -> datetime:
    """A wall-clock time in Berlin, as the UTC value the database would hold."""
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def shown(value: datetime, tz: str = BERLIN) -> str:
    return value.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")


def series(start: str, repeat: str, count: int, tz: str = BERLIN) -> list[str]:
    """The way the publisher walks through a series: each one is computed from the one before."""
    current, found = local(start, tz), []
    anchor = datetime.fromisoformat(start).day
    for _ in range(count):
        current = clock.next_occurrence(current, repeat, tz, current, anchor)
        found.append(shown(current, tz))
    return found


def test_no_day_is_lost_where_the_clocks_jump_over_midnight():
    """In Greenland 23:30 does not exist in the night when summer time begins, it becomes 00:30 of the next day."""
    def walk(start: str, repeat: str, count: int) -> list[str]:
        current, found = local(start, "America/Nuuk"), []
        for _ in range(count):
            current = clock.next_occurrence(current, repeat, "America/Nuuk", current, 26, "23:30")
            found.append(shown(current, "America/Nuuk"))
        return found

    assert walk("2027-03-26T23:30", "daily", 3) == ["2027-03-28 00:30", "2027-03-28 23:30", "2027-03-29 23:30"]
    assert walk("2027-03-20T23:30", "weekly", 3) == ["2027-03-28 00:30", "2027-04-03 23:30", "2027-04-10 23:30"]


# ---------------------------------------------------------------- storing times


def test_times_are_stored_in_utc():
    assert clock.iso(local("2027-07-01T18:00")) == "2027-07-01T16:00:00Z"
    assert clock.parse("2027-07-01T18:00:00+02:00") == clock.parse("2027-07-01T16:00:00Z") == local("2027-07-01T18:00")
    assert clock.parse(clock.iso(clock.now())) == clock.now().replace(microsecond=0)


@pytest.mark.parametrize("text", [
    "", "tomorrow", "2027-07-01T18:00", "2027-13-01T00:00Z", "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59Z", "9999-12-31T23:59:59-14:00",
])
def test_unusable_times(text):
    with pytest.raises(ValueError):
        clock.parse(text)


def test_a_time_without_zone_is_never_stored():
    with pytest.raises(ValueError):
        clock.iso(datetime(2027, 1, 1))


@pytest.mark.parametrize("name", ["Mars/Base", "../../etc/passwd", "/etc/passwd", "Europe/", "Europe", "a\0b", "Europe/Berlin\n", "x" * 5000])
def test_invalid_zones(name):
    with pytest.raises(ValueError, match="unknown time zone"):
        clock.zone(name)


def test_an_empty_zone_is_utc():
    assert clock.zone("").key == "UTC"


# ---------------------------------------------------------------- repeats


@pytest.mark.parametrize("start", ["2027-03-26T18:00", "2027-10-29T18:00"])  # the clocks change on March 28 and October 31
@pytest.mark.parametrize("repeat", ["daily", "weekdays", "weekly", "biweekly", "monthly"])
def test_six_in_the_evening_stays_six_in_the_evening(start, repeat):
    assert {entry[-5:] for entry in series(start, repeat, 6)} == {"18:00"}


def test_the_utc_time_moves_with_the_clocks():
    before = local("2027-03-27T18:00")
    after = clock.next_occurrence(before, "daily", BERLIN, before)
    assert (before.hour, after.hour) == (17, 16) and after - before == timedelta(hours=23)


def test_hours_that_do_not_exist_or_exist_twice():
    night = local("2027-03-27T02:30")
    assert shown(clock.next_occurrence(night, "daily", BERLIN, night)) == "2027-03-28 03:30"  # 02:30 is skipped that night
    autumn = local("2027-10-30T02:30")
    second = clock.next_occurrence(autumn, "daily", BERLIN, autumn)
    assert shown(second) == "2027-10-31 02:30"
    assert shown(clock.next_occurrence(second, "daily", BERLIN, second)) == "2027-11-01 02:30"  # not a second time that night


def test_monthly_on_the_31st_comes_back_to_the_31st():
    assert [entry[:10] for entry in series("2027-10-31T12:00", "monthly", 6)] == [
        "2027-11-30", "2027-12-31", "2028-01-31", "2028-02-29", "2028-03-31", "2028-04-30",
    ]
    assert [entry[:10] for entry in series("2028-02-29T12:00", "monthly", 2)] == ["2028-03-29", "2028-04-29"]


def test_weekdays_skip_the_weekend():
    assert [entry[:10] for entry in series("2027-04-01T09:00", "weekdays", 3)] == ["2027-04-02", "2027-04-05", "2027-04-06"]  # from a Thursday
    assert series("2027-04-03T09:00", "weekdays", 1)[0][:10] == "2027-04-05"  # planned on a Saturday


def test_only_the_next_one_after_a_long_time_off():
    start, now = local("2027-01-04T18:00"), local("2027-03-30T12:00")
    assert shown(clock.next_occurrence(start, "daily", BERLIN, now)) == "2027-03-30 18:00"
    assert shown(clock.next_occurrence(start, "weekly", BERLIN, now)) == "2027-04-05 18:00"  # still a Monday
    assert shown(clock.next_occurrence(start, "biweekly", BERLIN, now)) == "2027-04-12 18:00"  # and still the same rhythm


def test_a_repeat_never_equals_now():
    now = local("2027-01-04T18:00")
    assert clock.next_occurrence(now - timedelta(days=1), "daily", BERLIN, now) == now + timedelta(days=1)


def test_unknown_repeat():
    with pytest.raises(ValueError, match="unknown repeat"):
        clock.next_occurrence(clock.now(), "hourly", BERLIN, clock.now())


# ---------------------------------------------------------------- queue slots


def slot(weekday: int, time: str) -> dict:
    return {"weekday": weekday, "time": time}


def test_the_next_slot_is_the_nearest_one():
    slots = [slot(4, "18:00"), slot(0, "09:00"), slot(0, "08:00")]
    monday = local("2027-04-05T08:00")
    assert shown(clock.next_slot(slots, BERLIN, monday, set())) == "2027-04-05 09:00"  # 08:00 is now, so it is gone
    assert shown(clock.next_slot(slots, BERLIN, local("2027-04-05T10:00"), set())) == "2027-04-09 18:00"
    assert shown(clock.next_slot(slots, BERLIN, local("2027-04-10T10:00"), set())) == "2027-04-12 08:00"


def test_taken_slots_are_skipped():
    slots, now, taken, found = [slot(0, "09:00"), slot(2, "09:00")], local("2027-10-25T00:00"), set(), []
    for _ in range(4):
        entry = clock.next_slot(slots, BERLIN, now, taken)
        taken.add(clock.iso(entry))
        found.append(shown(entry))
    assert found == ["2027-10-25 09:00", "2027-10-27 09:00", "2027-11-01 09:00", "2027-11-03 09:00"]  # over the end of summer time


def test_slots_that_fall_together_in_the_skipped_hour():
    slots = [slot(6, "02:30"), slot(6, "03:30")]
    first = clock.next_slot(slots, BERLIN, local("2027-03-27T12:00"), set())
    second = clock.next_slot(slots, BERLIN, local("2027-03-27T12:00"), {clock.iso(first)})
    assert first != second and shown(second) == "2027-04-04 02:30"


def test_no_slot_at_all():
    assert clock.next_slot([], BERLIN, clock.now(), set()) is None


def test_every_slot_of_the_year_is_taken():
    now, taken = local("2027-04-05T00:00"), set()
    while entry := clock.next_slot([slot(0, "09:00")], BERLIN, now, taken):
        taken.add(clock.iso(entry))
    assert len(taken) == 53
