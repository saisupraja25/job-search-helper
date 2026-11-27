from datetime import datetime, timezone

import pytest

from scripts import run_scheduled_agent
from scripts.run_scheduled_agent import is_scheduled_time


def test_scheduled_time_follows_central_daylight_saving():
    assert is_scheduled_time(datetime(2026, 1, 15, 14, tzinfo=timezone.utc))
    assert is_scheduled_time(datetime(2026, 7, 15, 13, tzinfo=timezone.utc))
    assert not is_scheduled_time(datetime(2026, 1, 15, 13, tzinfo=timezone.utc))
    assert not is_scheduled_time(datetime(2026, 7, 15, 12, tzinfo=timezone.utc))


def test_scheduled_time_uses_saved_hour_and_allows_late_workflow_start():
    assert not is_scheduled_time(datetime(2026, 7, 15, 16, tzinfo=timezone.utc), "12:00")
    assert is_scheduled_time(datetime(2026, 7, 15, 17, tzinfo=timezone.utc), "12:00")
    assert is_scheduled_time(datetime(2026, 7, 15, 18, tzinfo=timezone.utc), "12:00")


def test_scheduled_time_rejects_non_hourly_settings():
    with pytest.raises(ValueError):
        is_scheduled_time(datetime(2026, 7, 15, 17, tzinfo=timezone.utc), "12:30")


def test_failed_scheduled_scan_releases_its_daily_claim(monkeypatch):
    class Client:
        closed = False

        def close(self):
            self.closed = True

    class Store:
        client = Client()
        released_date = None

        def search_settings(self):
            return {"scheduled_time": "08:00"}

        def claim_scheduled_run(self, run_date):
            self.claimed_date = run_date
            return True

        def release_scheduled_run(self, run_date):
            self.released_date = run_date
            return True

    class FixedDateTime:
        @staticmethod
        def now(tz):
            return datetime(2026, 7, 15, 12, tzinfo=tz)

    store = Store()
    monkeypatch.setattr(run_scheduled_agent.Store, "from_env", classmethod(lambda cls: store))
    monkeypatch.setattr(run_scheduled_agent, "datetime", FixedDateTime)
    monkeypatch.setattr(run_scheduled_agent.agent, "main", lambda: 1)
    monkeypatch.setattr("sys.argv", ["run_scheduled_agent.py"])

    assert run_scheduled_agent.main() == 1
    assert store.claimed_date == store.released_date == "2026-07-15"
    assert store.client.closed
