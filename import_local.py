"""One-time copy of the desktop version's saved data into MongoDB. Safe to run again (nothing is duplicated).

    .venv/bin/python import_local.py            # copies data/scan_history.json and data/applications.json

Imported scores were made with data/resume.pdf. They're saved under that resume's fingerprint, so if you upload
the same file as one of your master resumes they count straight away; with a different resume, the hourly agent
scores the jobs again.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from pymongo import UpdateOne  # noqa: E402

from jobhelper.priority import tags_for  # noqa: E402
from jobhelper.resume import extract_text  # noqa: E402
from jobhelper.store import JOB_KEYS, MAX_DESC_CHARS, Store, fingerprint  # noqa: E402
from jobhelper.visa import visa_label  # noqa: E402

DATA = ROOT / "data"
SCORE_KEYS = ("job_id", "score", "verdict", "why", "gaps", "resume_tip", "matched_skills", "domain_match")


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).astimezone()  # the scan saved local times
    except ValueError:
        return None


def history_ops(history: list[dict], resume_hash: str) -> list[UpdateOne]:
    ops = []
    for r in history:
        if not r.get("id") or r.get("visa") == "no":
            continue
        extra = dict(r.get("extra") or {})
        extra.update(visa=r.get("visa", extra.get("visa", "unknown")),
                     h1b_history=r.get("h1b_history", extra.get("h1b_history", 0)))
        job = {k: r[k] for k in JOB_KEYS if k in r}
        job.update(extra=extra, description=(r.get("description") or "")[:MAX_DESC_CHARS], visa=extra["visa"])
        job["tags"] = tags_for(job)
        job["visa_label"] = visa_label(extra)
        first = _when(r.get("scanned_at"))
        score = {k: r[k] for k in SCORE_KEYS if k in r}
        score["scored_at"] = first
        ops.append(UpdateOne({"_id": r["id"]}, {
            "$setOnInsert": {**job, "status": "new", "first_seen_at": first,
                             "last_seen_at": _when(r.get("last_seen_open")) or first},
            "$set": {f"scores.{resume_hash}": score},
        }, upsert=True))
    return ops


def main() -> int:
    store = Store.from_env()
    store.ensure_indexes()
    history_file, apps_file, resume_file = DATA / "scan_history.json", DATA / "applications.json", DATA / "resume.pdf"

    if history_file.exists():
        if not resume_file.exists():
            print("data/resume.pdf is missing, so the scores can't be linked to a resume. Skipping job history.")
        else:
            resume_hash = fingerprint(extract_text(resume_file.name, resume_file.read_bytes()))
            ops = history_ops(json.loads(history_file.read_text()), resume_hash)
            if ops:
                r = store.db.jobs.bulk_write(ops, ordered=False)
                print(f"Jobs: {len(ops)} imported ({r.upserted_count} new to the database). "
                      f"Their scores are for data/resume.pdf (fingerprint {resume_hash}).")
    else:
        print("No data/scan_history.json found.")

    if apps_file.exists():
        n = store.import_applications(json.loads(apps_file.read_text()))
        print(f"Applications: {n} imported.")
    else:
        print("No data/applications.json found.")

    changed = store.rerank()
    print(f"Ranking updated for {changed} jobs. Jobs show on the website once a master resume is uploaded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
