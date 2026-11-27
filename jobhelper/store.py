"""MongoDB storage, shared by the scheduled agent (agent.py) and website (api/index.py, on Vercel).

Collections (database MONGODB_DB, default "job_search_helper"):

  masters              Your two master resumes, _id "1" and "2": the file (compressed), its text, a label,
                       and the profile the AI read from it.
  jobs                 One document per job the agent found (_id = job id, e.g. "greenhouse:acme:123"):
                         the posting (title, company, location, links, first 2,500 characters of the description)
                         tags, visa       descriptive location, industry, and sponsorship metadata
                         first_seen_at    when the agent first found it
                         last_seen_at     the last time it was still listed (older than the last run = filled)
                         scores           the AI's score for each resume, keyed by that resume's fingerprint
                                          (so replacing a resume gets it re-scored, and the old score stays apart)
                         best, priority   best score among your current master resumes, used for ranking
                         status           "new", "applied" or "discarded"
                         cover_letters    AI drafts, keyed by resume fingerprint
  applications         One document per job you applied to (_id = job id): status (Applied, Interview, ...),
                       dates, and which resume file you used.
  application_resumes  The resume file you applied with, compressed (_id = job id).
  meta                 search locations, the latest agent run's summary, and when/where it last searched.
  agent_runs           One small summary per hourly run (history).
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import date, datetime, timedelta, timezone

from bson import Binary
from pymongo import DESCENDING, MongoClient, UpdateOne

from .compress import restore, shrink
from .filters import is_us_location
from .priority import priority_score

SLOTS = ("1", "2")
STATUSES = ["Applied", "Interview", "Offer", "Rejected", "Withdrawn"]
JOB_STATES = ("new", "applied", "discarded")
JOB_KEYS = ("id", "title", "company", "location", "url", "apply_url", "source", "remote", "description",
            "posted", "extra", "tags", "visa_label")
LIST_FIELDS = {"description": 0, "cover_letters": 0}  # left out of the job list to keep it fast
MAX_DESC_CHARS = 2500


class StoreNotConfigured(RuntimeError):
    pass


def now() -> datetime:
    return datetime.now(timezone.utc)


def fingerprint(resume_text: str) -> str:
    """Identifies one version of a resume; scores are saved under it."""
    return hashlib.sha256(" ".join(resume_text.split()).encode()).hexdigest()[:16]


def clean(doc):
    """Mongo document -> JSON-friendly value (dates as ISO text, no binary data)."""
    if isinstance(doc, dict):
        return {k: clean(v) for k, v in doc.items() if not isinstance(v, (bytes, Binary))}
    if isinstance(doc, list):
        return [clean(v) for v in doc]
    if isinstance(doc, datetime):
        return (doc if doc.tzinfo else doc.replace(tzinfo=timezone.utc)).isoformat()
    return doc


class Store:
    def __init__(self, uri: str, db_name: str = "job_search_helper", client: MongoClient | None = None):
        # One client per process; it reuses connections across requests.
        self.client = client or MongoClient(uri, serverSelectionTimeoutMS=10000, connectTimeoutMS=10000,
                                            maxPoolSize=10, appname="job-search-helper", tz_aware=True)
        self.db = self.client[db_name]
        self._indexed = False

    @classmethod
    def from_env(cls) -> "Store":
        uri = os.getenv("MONGODB_URI", "").strip()
        if not uri:
            raise StoreNotConfigured("MONGODB_URI is not set. Add your MongoDB connection string to the "
                                     "environment variables (.env on your Mac, Environment Variables on Vercel).")
        return cls(uri, os.getenv("MONGODB_DB", "job_search_helper").strip() or "job_search_helper")

    def ensure_indexes(self) -> None:
        if self._indexed:
            return
        self.db.jobs.create_index([("status", 1), ("priority", DESCENDING)])
        self.db.jobs.create_index("last_seen_at")
        self.db.applications.create_index("applied_on")
        self.db.agent_runs.create_index("started_at")
        self._indexed = True

    # ---- master resumes -----------------------------------------------------------------------

    def masters(self, with_text: bool = False) -> dict[str, dict]:
        fields = {"data": 0} if with_text else {"data": 0, "text": 0}
        return {d["_id"]: d for d in self.db.masters.find({}, fields)}

    def save_master(self, slot: str, label: str, name: str, content_type: str, data: bytes, text: str) -> dict:
        """A new file replaces that slot's resume. The agent reads its profile on its next run."""
        if slot not in SLOTS:
            raise ValueError("Unknown resume slot.")
        packed = shrink(name, data)
        doc = {"_id": slot, "label": label or name, "name": name, "content_type": content_type,
               "size": packed["original_size"], "stored_size": packed["stored_size"], "encoding": packed["encoding"],
               "data": Binary(packed["stored"]), "text": text, "text_hash": fingerprint(text), "uploaded_at": now()}
        old = self.db.masters.find_one({"_id": slot}, {"profile": 1, "profile_hash": 1, "analyzed_at": 1})
        if old and old.get("profile_hash") == doc["text_hash"]:  # same resume again: keep its profile
            doc.update(profile=old["profile"], profile_hash=old["profile_hash"], analyzed_at=old.get("analyzed_at"))
        self.db.masters.replace_one({"_id": slot}, doc, upsert=True)
        return doc

    def rename_master(self, slot: str, label: str) -> None:
        self.db.masters.update_one({"_id": slot}, {"$set": {"label": label}})

    def master_file(self, slot: str) -> tuple[dict, bytes] | None:
        doc = self.db.masters.find_one({"_id": slot})
        return (doc, restore(bytes(doc["data"]), doc.get("encoding", "none"))) if doc else None

    def delete_master(self, slot: str) -> None:
        self.db.masters.delete_one({"_id": slot})

    def set_master_profile(self, slot: str, profile: dict, text_hash: str) -> None:
        self.db.masters.update_one({"_id": slot}, {"$set": {"profile": profile, "profile_hash": text_hash,
                                                            "analyzed_at": now()}})

    # ---- jobs (written by the agent) ----------------------------------------------------------

    def upsert_found(self, jobs: list[dict], seen_at: datetime) -> int:
        """Save jobs from a scan. New ones start as "new"; existing ones keep scores and status.
        Returns how many were new."""
        if not jobs:
            return 0
        ops = []
        for j in jobs:
            fields = {k: j[k] for k in JOB_KEYS if k in j}
            fields["description"] = (fields.get("description") or "")[:MAX_DESC_CHARS]
            fields["visa"] = (j.get("extra") or {}).get("visa", "unknown")
            ops.append(UpdateOne({"_id": j["id"]}, {"$set": {**fields, "last_seen_at": seen_at},
                                                    "$setOnInsert": {"first_seen_at": seen_at, "status": "new"}},
                                 upsert=True))
        return self.db.jobs.bulk_write(ops, ordered=False).upserted_count

    def jobs_by_ids(self, ids, fields: dict | None = None) -> dict[str, dict]:
        return {d["_id"]: d for d in self.db.jobs.find({"_id": {"$in": list(ids)}}, fields)}

    def save_scores(self, resume_hash: str, scores: dict[str, dict]) -> None:
        if scores:
            at = now()
            self.db.jobs.bulk_write([UpdateOne({"_id": jid}, {"$set": {
                f"scores.{resume_hash}": {**s, "scored_at": at}, "last_scored_at": at,
            }})
                                     for jid, s in scores.items()], ordered=False)

    def rerank(self, ids=None) -> int:
        """Recompute each job's best score (among the current master resumes) and its ranking."""
        current = {d["text_hash"]: slot for slot, d in self.masters().items()}
        query = {"_id": {"$in": list(ids)}} if ids is not None else {}
        fields = {"scores": 1, "title": 1, "description": 1, "company": 1, "location": 1, "extra": 1,
                  "source": 1, "best": 1, "priority": 1}
        ops = []
        for d in self.db.jobs.find(query, fields):
            options = [(s["score"], h) for h, s in (d.get("scores") or {}).items() if h in current]
            if options:
                score, h = max(options)
                best = {"score": score, "slot": current[h], "hash": h}
                prio = priority_score(score)
            else:
                best, prio = None, None
            if best != d.get("best") or prio != d.get("priority"):
                ops.append(UpdateOne({"_id": d["_id"]}, {"$set": {"best": best, "priority": prio}}))
        for i in range(0, len(ops), 500):
            self.db.jobs.bulk_write(ops[i:i + 500], ordered=False)
        return len(ops)

    # ---- jobs (read and changed by the website) -----------------------------------------------

    def list_jobs(
        self,
        state: str = "new",
        *,
        min_score: int = 0,
        open_since: datetime | None = None,
        text: str = "",
        locations: list[str] | None = None,
        posted_after: str | None = None,
        posted_before: str | None = None,
        skip: int = 0,
        limit: int = 100,
    ) -> tuple[list[dict], int]:
        if state not in JOB_STATES:
            raise ValueError("Unknown job list.")
        q: dict = {"status": state}
        if state == "new":
            q["best.score"] = {"$gte": min_score}
        and_ = []
        if open_since:
            q["last_seen_at"] = {"$gte": open_since}
        if locations:
            and_.append({"$or": [
                {"location": {"$regex": re.escape(location), "$options": "i"}}
                for location in locations
            ]})
        if posted_after or posted_before:
            posted: dict = {}
            if posted_after:
                posted["$gte"] = posted_after
            if posted_before:
                posted["$lte"] = posted_before
            q["posted"] = posted
        if text.strip():
            rx = {"$regex": re.escape(text.strip()[:80]), "$options": "i"}
            and_.append({"$or": [{"title": rx}, {"company": rx}, {"location": rx}]})
        if and_:
            q["$and"] = and_
        sort = [("best.score", DESCENDING), ("first_seen_at", DESCENDING)] if state == "new" \
            else [("status_at", DESCENDING)]
        if state == "new" and not locations:
            docs = list(self.db.jobs.find(q, LIST_FIELDS).sort(sort))
            docs = [d for d in docs if is_us_location(d.get("location", ""), bool(d.get("remote")))]
            total = len(docs)
            start = max(0, skip)
            return docs[start:start + max(1, min(limit, 200))], total
        total = self.db.jobs.count_documents(q)
        docs = list(self.db.jobs.find(q, LIST_FIELDS).sort(sort).skip(max(0, skip)).limit(max(1, min(limit, 200))))
        return docs, total

    def search_settings(self) -> dict:
        doc = self.db.meta.find_one({"_id": "search_settings"}) or {}
        return {"locations": doc.get("locations") or [], "scheduled_time": doc.get("scheduled_time") or "08:00"}

    def save_search_settings(self, locations: list[str], scheduled_time: str = "08:00") -> dict:
        self.db.meta.update_one(
            {"_id": "search_settings"},
            {"$set": {"locations": locations, "scheduled_time": scheduled_time}},
            upsert=True,
        )
        return {"locations": locations, "scheduled_time": scheduled_time}

    def claim_scheduled_run(self, run_date: str) -> bool:
        self.db.meta.update_one(
            {"_id": "search_settings"},
            {"$setOnInsert": {"locations": [], "scheduled_time": "08:00"}},
            upsert=True,
        )
        result = self.db.meta.update_one(
            {"_id": "search_settings", "last_scheduled_date": {"$ne": run_date}},
            {"$set": {"last_scheduled_date": run_date}},
        )
        return result.modified_count == 1

    def release_scheduled_run(self, run_date: str) -> bool:
        result = self.db.meta.update_one(
            {"_id": "search_settings", "last_scheduled_date": run_date},
            {"$unset": {"last_scheduled_date": ""}},
        )
        return result.modified_count == 1

    def high_fit_new_jobs(
        self, since: datetime, *, min_score: int = 70, locations: list[str] | None = None, limit: int = 10
    ) -> tuple[list[dict], int]:
        query: dict = {
            "status": "new",
            "best.score": {"$gte": min_score},
            "$or": [
                {"first_seen_at": {"$gte": since}},
                {"last_scored_at": {"$gte": since}},
            ],
        }
        if locations:
            query["$and"] = [{"$or": [
                {"location": {"$regex": re.escape(location), "$options": "i"}}
                for location in locations
            ]}]
        sort = [("best.score", DESCENDING), ("first_seen_at", DESCENDING)]
        if not locations:
            docs = list(self.db.jobs.find(query, LIST_FIELDS).sort(sort))
            docs = [d for d in docs if is_us_location(d.get("location", ""), bool(d.get("remote")))]
            return docs[:max(1, min(limit, 50))], len(docs)
        total = self.db.jobs.count_documents(query)
        docs = list(self.db.jobs.find(query, LIST_FIELDS).sort(sort).limit(max(1, min(limit, 50))))
        return docs, total

    def job(self, job_id: str) -> dict | None:
        return self.db.jobs.find_one({"_id": job_id})

    def counts(self, locations: list[str] | None = None) -> dict:
        def new_job_count(query: dict) -> int:
            if locations:
                query["$or"] = [
                    {"location": {"$regex": re.escape(location), "$options": "i"}}
                    for location in locations
                ]
                return self.db.jobs.count_documents(query)
            docs = self.db.jobs.find(query, {"location": 1, "remote": 1})
            return sum(is_us_location(d.get("location", ""), bool(d.get("remote"))) for d in docs)

        out = {}
        for state in JOB_STATES:
            query: dict = {"status": state}
            if state == "new":
                query["best"] = {"$ne": None}
                out[state] = new_job_count(query)
            else:
                out[state] = self.db.jobs.count_documents(query)
        out["unscored"] = new_job_count({"status": "new", "best": None})
        return out

    def set_job_status(self, job_id: str, state: str) -> dict | None:
        """Mark a job "applied", "discarded", or back to "new". Applying also adds it to your applications;
        moving it back to "new" removes the application and the resume you attached."""
        if state not in JOB_STATES:
            raise ValueError("Unknown job status.")
        job = self.db.jobs.find_one_and_update({"_id": job_id}, {"$set": {"status": state, "status_at": now()}},
                                               projection={"description": 0})
        if not job:
            return None
        if state == "applied":
            self.mark_application({**job, "id": job_id}, "Applied")
        else:
            self.remove_application(job_id, reset_job=False)
        return job

    def save_letter(self, job_id: str, resume_hash: str, text: str) -> None:
        self.db.jobs.update_one({"_id": job_id}, {"$set": {f"cover_letters.{resume_hash}": text}})

    # ---- applications -------------------------------------------------------------------------

    def applications(self) -> dict[str, dict]:
        return {d.pop("_id"): clean(d) for d in self.db.applications.find()}

    def mark_application(self, job: dict, status: str = "Applied") -> None:
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r}")
        today = date.today().isoformat()
        best = job.get("best") or {}
        self.db.applications.update_one({"_id": job["id"]}, {
            "$set": {"title": job.get("title", ""), "company": job.get("company", ""),
                     "location": job.get("location", ""), "url": job.get("apply_url") or job.get("url", ""),
                     "status": status, "updated_on": today, "fit": best.get("score")},
            "$setOnInsert": {"applied_on": today},
        }, upsert=True)

    def set_application_status(self, job_id: str, status: str) -> bool:
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r}")
        r = self.db.applications.update_one({"_id": job_id}, {"$set": {"status": status,
                                                                      "updated_on": date.today().isoformat()}})
        return r.matched_count == 1

    def remove_application(self, job_id: str, reset_job: bool = True) -> None:
        self.db.applications.delete_one({"_id": job_id})
        self.db.application_resumes.delete_one({"_id": job_id})
        if reset_job:
            self.db.jobs.update_one({"_id": job_id, "status": "applied"}, {"$set": {"status": "new", "status_at": now()}})

    def attach_resume(self, job_id: str, name: str, content_type: str, data: bytes) -> dict | None:
        """Save (compressed) the resume you applied with. Returns the size details, or None if no such application."""
        if not self.db.applications.find_one({"_id": job_id}, {"_id": 1}):
            return None
        packed = shrink(name, data)
        info = {"name": name, "content_type": content_type, "original_size": packed["original_size"],
                "stored_size": packed["stored_size"], "uploaded_at": now()}
        self.db.application_resumes.replace_one({"_id": job_id}, {
            "_id": job_id, **info, "encoding": packed["encoding"], "data": Binary(packed["stored"])}, upsert=True)
        self.db.applications.update_one({"_id": job_id}, {"$set": {"resume": info}})
        return info

    def application_resume(self, job_id: str) -> tuple[dict, bytes] | None:
        doc = self.db.application_resumes.find_one({"_id": job_id})
        return (doc, restore(bytes(doc["data"]), doc.get("encoding", "none"))) if doc else None

    def delete_application_resume(self, job_id: str) -> None:
        self.db.application_resumes.delete_one({"_id": job_id})
        self.db.applications.update_one({"_id": job_id}, {"$unset": {"resume": ""}})

    def import_applications(self, apps: dict[str, dict]) -> int:
        """Add applications from an exported file (same shape as data/applications.json). Returns how many."""
        today = date.today().isoformat()
        ops, ids = [], []
        for jid, a in apps.items():
            if not isinstance(jid, str) or not jid or not isinstance(a, dict) or not a.get("title"):
                continue
            doc = {"title": str(a["title"]), "company": str(a.get("company") or ""),
                   "location": str(a.get("location") or ""), "url": str(a.get("url") or ""),
                   "status": a.get("status") if a.get("status") in STATUSES else "Applied",
                   "applied_on": str(a.get("applied_on") or today), "updated_on": str(a.get("updated_on") or today)}
            if a.get("note"):
                doc["note"] = str(a["note"])
            ops.append(UpdateOne({"_id": jid}, {"$set": doc}, upsert=True))
            ids.append(jid)
        if ops:
            self.db.applications.bulk_write(ops, ordered=False)
            self.db.jobs.update_many({"_id": {"$in": ids}}, {"$set": {"status": "applied", "status_at": now()}})
        return len(ops)

    # ---- agent runs ---------------------------------------------------------------------------

    def save_run(self, summary: dict) -> None:
        self.db.meta.replace_one({"_id": "agent"}, {"_id": "agent", **summary}, upsert=True)
        self.db.agent_runs.insert_one(dict(summary))
        old = now() - timedelta(days=30)
        self.db.agent_runs.delete_many({"started_at": {"$lt": old}})

    def last_run(self) -> dict | None:
        return self.db.meta.find_one({"_id": "agent"})

    def mark_searched(self, at: datetime, locations: list[str] | None = None) -> None:
        self.db.meta.replace_one(
            {"_id": "last_search"},
            {"_id": "last_search", "at": at, "locations": locations or []},
            upsert=True,
        )

    def last_searched(self) -> datetime | None:
        doc = self.db.meta.find_one({"_id": "last_search"})
        return doc["at"] if doc else None

    def last_search_locations(self) -> list[str]:
        doc = self.db.meta.find_one({"_id": "last_search"})
        return (doc or {}).get("locations") or []
