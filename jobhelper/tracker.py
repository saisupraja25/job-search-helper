"""Remembers which jobs you applied to, saved in data/applications.json on your computer."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import date
from pathlib import Path

STATUSES = ["Applied", "Interview", "Offer", "Rejected", "Withdrawn"]


class Tracker:
    def __init__(self, path: str | Path = Path(__file__).resolve().parent.parent / "data" / "applications.json"):
        self.path = Path(path)

    def load(self) -> dict[str, dict]:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (json.JSONDecodeError, OSError):
            # Don't lose a corrupt file silently: keep a copy, start fresh.
            if self.path.exists():
                self.path.rename(self.path.with_suffix(".corrupt.json"))
            return {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, self.path)  # atomic: never leaves a half-written file

    def mark(self, job: dict, status: str = "Applied", note: str = "") -> None:
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r}")
        data = self.load()
        entry = data.get(job["id"], {})
        entry.update({
            "title": job["title"], "company": job["company"], "location": job.get("location", ""),
            "url": job.get("apply_url") or job.get("url", ""), "status": status,
            "applied_on": entry.get("applied_on") or date.today().isoformat(),
            "updated_on": date.today().isoformat(),
        })
        if note:
            entry["note"] = note
        data[job["id"]] = entry
        self._save(data)

    def remove(self, job_id: str) -> None:
        data = self.load()
        if data.pop(job_id, None) is not None:
            self._save(data)
