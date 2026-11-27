"""Run the cloud job scan at its saved Central Time, or immediately with --force."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import agent  # noqa: E402
from jobhelper.store import Store  # noqa: E402

CENTRAL = ZoneInfo("America/Chicago")


def is_scheduled_time(current: datetime | None = None, scheduled_time: str = "08:00") -> bool:
    target = time.fromisoformat(scheduled_time)
    if target.minute or target.second or target.microsecond or scheduled_time != target.strftime("%H:%M"):
        raise ValueError("scheduled_time must be a whole-hour HH:00 value")
    current = current or datetime.now(CENTRAL)
    local = current.replace(tzinfo=CENTRAL) if current.tzinfo is None else current.astimezone(CENTRAL)
    return local.time().replace(tzinfo=None) >= target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="run now instead of checking the schedule")
    args = parser.parse_args()
    store = None
    claimed_date = None
    if not args.force:
        store = Store.from_env()
        settings = store.search_settings()
        current = datetime.now(CENTRAL)
        scheduled_time = settings["scheduled_time"]
        if not is_scheduled_time(current, scheduled_time):
            store.client.close()
            print(f"Before the {scheduled_time} America/Chicago scan time; skipping.")
            return 0
        claimed_date = current.date().isoformat()
        if not store.claim_scheduled_run(claimed_date):
            store.client.close()
            print("The scheduled scan has already run today; skipping.")
            return 0
    sys.argv = ["agent.py"]
    result = 1
    try:
        result = agent.main()
        return result
    finally:
        if store:
            try:
                if claimed_date and result != 0 and not store.release_scheduled_run(claimed_date):
                    raise RuntimeError("Could not release the scheduled scan claim after a failed run.")
            finally:
                store.client.close()


if __name__ == "__main__":
    sys.exit(main())
