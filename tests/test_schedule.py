from datetime import datetime, timezone

from scripts.run_scheduled_agent import is_scheduled_time


def test_scheduled_time_follows_central_daylight_saving():
    assert is_scheduled_time(datetime(2026, 1, 15, 14, tzinfo=timezone.utc))
    assert is_scheduled_time(datetime(2026, 7, 15, 13, tzinfo=timezone.utc))
    assert not is_scheduled_time(datetime(2026, 1, 15, 13, tzinfo=timezone.utc))
    assert not is_scheduled_time(datetime(2026, 7, 15, 14, tzinfo=timezone.utc))
