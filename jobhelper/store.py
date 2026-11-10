"""MongoDB storage for the web version: your resume, profile, every job found, AI scores and applications.

Collections (in the database named by MONGODB_DB, default "job_search_helper"):
  resumes       one document (_id "me"): the original file, its type and size, and the text read from it
  profiles      one document (_id "me"): what the AI read from your resume, and your search keywords
  jobs          one document per job found (_id = job id, e.g. "greenhouse:acme:123"), with the AI's
                score ("ai"), cover letter, and when it was first and last seen
  applications  one document per job you applied to (_id = job id), with its status
  meta          _id "last_search": which jobs your latest search scored

This is a single-user app (one password), so the resume and profile are stored under the fixed id "me".
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone

from bson import Binary
from pymongo import MongoClient, UpdateOne

ME = "me"
STATUSES = ["Applied", "Interview", "Offer", "Rejected", "Withdrawn"]
JOB_KEYS = ("id", "title", "company", "location", "url", "apply_url", "source", "remote", "description",
            "posted", "extra", "tags", "visa_label")


class StoreNotConfigured(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clean(doc: dict | None) -> dict | None:
    """Mongo document -> JSON-friendly dict (dates as ISO text, no binary data)."""
    if doc is None:
        return None
    out = {}
    for k, v in doc.items():
        if isinstance(v, (bytes, Binary)):
            continue
        out[k] = v.isoformat() if isinstance(v, datetime) else v
    return out


class Store:
    def __init__(self, uri: str, db_name: str = "job_search_helper", client: MongoClient | None = None):
        # One client per server instance; it reuses connections across requests.
        self.client = client or MongoClient(uri, serverSelectionTimeoutMS=8000, connectTimeoutMS=8000,
                                            maxPoolSize=10, appname="job-search-helper", tz_aware=True)
        self.db = self.client[db_name]
        self._indexed = False

    @classmethod
    def from_env(cls) -> "Store":
        uri = os.getenv("MONGODB_URI", "").strip()
        if not uri:
            raise StoreNotConfigured("MONGODB_URI is not set. Add your MongoDB connection string in Vercel's "
                                     "Environment Variables.")
        return cls(uri, os.getenv("MONGODB_DB", "job_search_helper").strip() or "job_search_helper")

    def ensure_indexes(self) -> None:
        if self._indexed:
            return
        self.db.jobs.create_index("last_seen_at")
        self.db.jobs.create_index("ai.score")
        self.db.applications.create_index("applied_on")
        self._indexed = True

    # ---- resume and profile -------------------------------------------------------------------

    def save_resume(self, name: str, content_type: str, data: bytes, text: str) -> None:
        """A new resume replaces the old one, and the profile read from the old one is removed."""
        self.db.resumes.replace_one({"_id": ME}, {
            "_id": ME, "name": name, "content_type": content_type or "application/octet-stream",
            "size": len(data), "data": Binary(data), "text": text, "uploaded_at": _now(),
        }, upsert=True)
        self.db.profiles.delete_one({"_id": ME})
        self.db.meta.delete_one({"_id": "last_search"})

    def resume(self) -> dict | None:
        """Resume details and text, without the file itself."""
        return self.db.resumes.find_one({"_id": ME}, {"data": 0})

    def resume_file(self) -> dict | None:
        return self.db.resumes.find_one({"_id": ME})

    def forget_resume(self) -> None:
        self.db.resumes.delete_one({"_id": ME})
        self.db.profiles.delete_one({"_id": ME})
        self.db.meta.delete_one({"_id": "last_search"})

    def save_profile(self, profile: dict, keywords: list[str], roles: str) -> None:
        self.db.profiles.replace_one({"_id": ME}, {"_id": ME, "profile": profile, "keywords": keywords,
                                                   "roles": roles, "analyzed_at": _now()}, upsert=True)

    def profile(self) -> dict | None:
        return self.db.profiles.find_one({"_id": ME})

    def save_keywords(self, keywords: list[str]) -> None:
        self.db.profiles.update_one({"_id": ME}, {"$set": {"keywords": keywords}})

    # ---- jobs ---------------------------------------------------------------------------------

    def upsert_jobs(self, jobs: list[dict]) -> None:
        """Save jobs from a search. Keeps their score, cover letter and first-seen date."""
        if not jobs:
            return
        now = _now()
        ops = [UpdateOne({"_id": j["id"]},
                         {"$set": {**{k: j[k] for k in JOB_KEYS if k in j}, "last_seen_at": now},
                          "$setOnInsert": {"first_seen_at": now}}, upsert=True)
               for j in jobs]
        self.db.jobs.bulk_write(ops, ordered=False)

    def jobs_by_ids(self, ids: list[str]) -> dict[str, dict]:
        return {d["_id"]: d for d in self.db.jobs.find({"_id": {"$in": list(ids)}})}

    def save_scores(self, scores: dict[str, dict]) -> None:
        if not scores:
            return
        now = _now()
        self.db.jobs.bulk_write([UpdateOne({"_id": jid}, {"$set": {"ai": s, "scored_at": now}})
                                 for jid, s in scores.items()], ordered=False)

    def save_letter(self, job_id: str, text: str) -> None:
        self.db.jobs.update_one({"_id": job_id}, {"$set": {"cover_letter": text, "letter_at": _now()}})

    def set_last_search(self, keywords: list[str], include_remote: bool, total_found: int, job_ids: list[str]) -> None:
        self.db.meta.replace_one({"_id": "last_search"}, {
            "_id": "last_search", "keywords": keywords, "include_remote": include_remote,
            "total_found": total_found, "job_ids": job_ids, "searched_at": _now(),
        }, upsert=True)

    def last_search(self) -> dict | None:
        return self.db.meta.find_one({"_id": "last_search"})

    # ---- applications -------------------------------------------------------------------------

    def applications(self) -> dict[str, dict]:
        return {d.pop("_id"): _clean(d) for d in self.db.applications.find()}

    def mark_application(self, job: dict, status: str = "Applied") -> None:
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r}")
        today = date.today().isoformat()
        self.db.applications.update_one({"_id": job["id"]}, {
            "$set": {"title": job.get("title", ""), "company": job.get("company", ""),
                     "location": job.get("location", ""), "url": job.get("apply_url") or job.get("url", ""),
                     "status": status, "updated_on": today},
            "$setOnInsert": {"applied_on": today},
        }, upsert=True)

    def set_application_status(self, job_id: str, status: str) -> bool:
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r}")
        r = self.db.applications.update_one({"_id": job_id}, {"$set": {"status": status,
                                                                      "updated_on": date.today().isoformat()}})
        return r.matched_count == 1

    def remove_application(self, job_id: str) -> None:
        self.db.applications.delete_one({"_id": job_id})

    def import_applications(self, apps: dict[str, dict]) -> int:
        """Add applications from an exported file (same shape as data/applications.json). Returns how many."""
        today = date.today().isoformat()
        ops = []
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
        if ops:
            self.db.applications.bulk_write(ops, ordered=False)
        return len(ops)

    # ---- everything the page shows on load ----------------------------------------------------

    def snapshot(self) -> dict:
        resume = self.resume()
        prof = self.profile()
        last = self.last_search()
        jobs, scores, letters = {}, {}, {}
        if last:
            for jid, d in self.jobs_by_ids(last.get("job_ids", [])).items():
                d = _clean(d)
                d.pop("_id", None)
                if d.get("ai"):
                    scores[jid] = d.pop("ai")
                if d.get("cover_letter"):
                    letters[jid] = d.pop("cover_letter")
                jobs[jid] = d
        return {
            "resume": {"name": resume["name"], "size": resume.get("size", 0),
                       "uploaded_at": _clean(resume)["uploaded_at"]} if resume else None,
            "profile": prof["profile"] if prof else None,
            "keywords": prof.get("keywords", []) if prof else [],
            "last_search": {k: v for k, v in _clean(last).items() if k not in ("_id", "job_ids")} if last else None,
            "jobs": jobs, "scores": scores, "letters": letters,
            "applications": self.applications(),
            "saved_jobs": self.db.jobs.estimated_document_count(),
        }
