"""Hourly job agent: searches the job boards for your two master resumes and saves everything to MongoDB.

Runs on your Mac (installed with scripts/install_agent.sh, which runs it every hour), or by hand:
    .venv/bin/python agent.py                 # one run
    .venv/bin/python agent.py --per-resume 30 # score more new jobs this run

Each run:
  1. Reads your master resumes from the database (upload them on the website). A resume that's new or
     changed is read by the AI once, and its profile is saved.
  2. Searches about 180 company job boards plus Hacker News, using the job titles from both resumes.
  3. Saves every matching job (new ones as "new"; jobs you applied to or discarded keep their status), and
     notes which are still listed, so filled jobs can be hidden.
  4. Has the AI score up to --per-resume new jobs against EACH resume (best candidates first), and saves
     the scores. Jobs not scored yet are picked up in later runs.
  5. Ranks every job by its best score and your preferences (Houston, H-1B, energy, AI/data roles).
Settings come from .env: MONGODB_URI, LLM_API_KEY (and LLM_BASE_URL / LLM_MODEL if not Groq).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from jobhelper import llm as ai  # noqa: E402
from jobhelper.filters import is_houston, keyword_overlap, normalize_keywords, title_ok  # noqa: E402
from jobhelper.models import ResumeProfile  # noqa: E402
from jobhelper.priority import FOCUS, FOCUS_TITLES, HOUSTON_ONLY_TITLES, scan_order, tags_for  # noqa: E402
from jobhelper.sources import search_all  # noqa: E402
from jobhelper.store import Store, now  # noqa: E402
from jobhelper.visa import visa_label  # noqa: E402

log = logging.getLogger("agent")


def make_llm() -> ai.LLM:
    return ai.LLM(
        base_url=os.getenv("LLM_BASE_URL", ai.PRESETS["groq"][0]).strip(),
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        model=os.getenv("LLM_MODEL", ai.PRESETS["groq"][1]).strip(),
        batch_size=max(1, int(os.getenv("LLM_BATCH_SIZE", "3") or 3)),
    )


def ensure_profiles(store: Store, llm: ai.LLM, masters: dict[str, dict], errors: list[str]) -> dict[str, ResumeProfile]:
    """The AI's reading of each master resume, done once per resume version."""
    profiles = {}
    for slot, m in sorted(masters.items()):
        if m.get("profile") and m.get("profile_hash") == m["text_hash"]:
            profiles[slot] = ResumeProfile(**m["profile"])
            continue
        try:
            p = ai.analyze_resume(llm, m["text"], FOCUS)
            store.set_master_profile(slot, p.model_dump(), m["text_hash"])
            profiles[slot] = p
            log.info("Read master resume %s (%s)", slot, m.get("label"))
        except ai.AIError as e:
            errors.append(f"Could not read resume {slot} ({m.get('label')}): {e}")
            if m.get("profile"):  # e.g. today's AI limit is used up: the older reading still works
                profiles[slot] = ResumeProfile(**m["profile"])
    return profiles


def run(store: Store, llm: ai.LLM, per_resume: int = 15, include_remote: bool = True) -> dict:
    started = now()
    t0 = time.time()
    errors: list[str] = []
    store.ensure_indexes()
    masters = store.masters(with_text=True)
    summary = {"started_at": started, "masters": len(masters), "found": 0, "new_jobs": 0, "scored": {},
               "ai_requests": 0, "errors": errors}
    if not masters:
        errors.append("No master resumes yet. Upload them on the website (Master resumes tab).")
        summary["finished_at"] = now()
        store.save_run(summary)
        return summary
    if llm.configured:
        raise ai.AIError(llm.configured)

    profiles = ensure_profiles(store, llm, masters, errors)
    keywords = []
    for p in profiles.values():
        keywords += p.search_keywords
    core = normalize_keywords(keywords + FOCUS_TITLES)

    # 2-3. Search and save.
    found = search_all(normalize_keywords(core + HOUSTON_ONLY_TITLES), include_remote)
    found = [j for j in found if is_houston(j.location) or title_ok(j.title, core)]
    docs = []
    for j in found:
        d = j.to_dict()
        d["tags"] = tags_for(d)
        d["visa_label"] = visa_label(j.extra)
        docs.append(d)
    summary["found"] = len(found)
    summary["new_jobs"] = store.upsert_found(docs, started)
    store.mark_searched(started)  # jobs not seen since this moment are no longer listed
    log.info("Found %d matching jobs (%d new)", len(found), summary["new_jobs"])

    # 4. Score new jobs against each resume, best candidates first.
    by_id = {j.id: j for j in found if j.extra.get("visa") != "no"}
    saved = store.jobs_by_ids(by_id, {"scores": 1, "status": 1})
    touched = set()
    stop = False
    for slot, m in sorted(masters.items()):
        profile = profiles.get(slot)
        if not profile or stop:
            continue
        h = m["text_hash"]
        todo = [by_id[i] for i, d in saved.items()
                if d.get("status") == "new" and h not in (d.get("scores") or {})]
        todo.sort(key=lambda j: scan_order(j.to_dict(), keyword_overlap(f"{j.title} {j.description}", profile.skills)),
                  reverse=True)
        batch = todo[:per_resume]
        if not batch:
            summary["scored"][slot] = 0
            continue
        try:
            scores = ai.score_jobs(llm, m["text"], profile, batch, focus=FOCUS)
        except ai.AIError as e:
            errors.append(f"Scoring for resume {slot} stopped: {e}")
            scores = {}
            stop = any(w in str(e) for w in ("API key", "today's free", "not found", "connect"))
        store.save_scores(h, {k: v.model_dump() for k, v in scores.items()})
        touched |= set(scores)
        summary["scored"][slot] = len(scores)
        summary[f"waiting_{slot}"] = len(todo) - len(scores)
        log.info("Resume %s: scored %d, %d still waiting", slot, len(scores), len(todo) - len(scores))

    # 5. Rank. All jobs, so a replaced resume's old scores stop counting straight away.
    store.rerank()
    summary.update(ai_requests=llm.requests_made, finished_at=now(), seconds=round(time.time() - t0))
    store.save_run(summary)
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--per-resume", type=int, default=15, help="new jobs to score per resume each run")
    ap.add_argument("--houston-only", action="store_true", help="skip remote jobs")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logging.getLogger("jobhelper.sources").setLevel(logging.ERROR)  # one slow board isn't news
    store = None
    try:
        store = Store.from_env()
        s = run(store, make_llm(), args.per_resume, not args.houston_only)
    except Exception as e:  # noqa: BLE001  (shown in the log and on the website; the next run tries again)
        log.exception("Agent run failed: %s", e)
        try:
            if store:
                store.save_run({"started_at": now(), "finished_at": now(), "failed": True, "errors": [str(e)[:500]]})
        except Exception:  # noqa: BLE001  (e.g. the database itself is unreachable)
            pass
        return 1
    print(f"Done: {s['found']} jobs found, {s['new_jobs']} new, scored {s['scored']}, "
          f"{s['ai_requests']} AI requests." + (f" Notes: {' | '.join(s['errors'])}" if s["errors"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
