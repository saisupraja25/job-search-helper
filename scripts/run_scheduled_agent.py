"""Run the cloud job scan at 8 AM America/Chicago, or immediately with --force."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import agent  # noqa: E402

CENTRAL = ZoneInfo("America/Chicago")


def is_scheduled_time(current: datetime | None = None) -> bool:
    current = current or datetime.now(CENTRAL)
    return current.astimezone(CENTRAL).hour == 8


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="run now instead of checking the schedule")
    args = parser.parse_args()
    if not args.force and not is_scheduled_time():
        print("Outside the 8 AM America/Chicago scan window; skipping.")
        return 0
    sys.argv = ["agent.py"]
    return agent.main()


if __name__ == "__main__":
    sys.exit(main())
