"""One scan cycle: find new jobs, rank them against your resume, report the best.

Run it by hand or on a schedule:
    .venv/bin/python scan.py                      # uses data/resume.pdf
    .venv/bin/python scan.py --resume path/to/cv.pdf --top 5

Each cycle only scores jobs it hasn't scored before (remembered in data/seen.json),
so running it several times a day keeps surfacing new openings without wasting AI requests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from jobhelper import llm as ai  # noqa: E402
from jobhelper.filters import is_houston, keyword_overlap, normalize_keywords, title_ok  # noqa: E402
from jobhelper.models import Job, ResumeProfile  # noqa: E402
from jobhelper.priority import FOCUS, is_energy, priority_score, scan_order, tags_for  # noqa: E402
from jobhelper.resume import extract_text  # noqa: E402
from jobhelper.sources import search_all  # noqa: E402
from jobhelper.visa import visa_label  # noqa: E402

DATA = ROOT / "data"
DEFAULT_FOCUS = FOCUS
FOCUS_TITLES = [
    "ai engineer", "llm", "genai", "gen ai", "generative ai", "applied ai", "ai/ml engineer",
    "ai software engineer", "agentic", "ai developer", "forward deployed engineer", "ai data engineer",
    "data engineer", "data platform", "analytics engineer", "etl developer", "big data",
    "software engineer", "backend engineer", "software developer", "machine learning engineer", "ml engineer",
]
# Wider titles energy companies use; only kept for HOUSTON jobs so remote results don't fill with noise.
HOUSTON_ONLY_TITLES = [
    "data and analytics", "data analytics", "data architect", "data integration", "digital technology",
    "automation engineer", "developer", "cloud engineer", "solutions engineer", "ai", "data scientist",
]


def _load(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _save(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1))
    os.replace(tmp, path)


def get_profile(llm: ai.LLM, resume_path: Path, resume_text: str, focus: str) -> ResumeProfile:
    """Analyze the resume once and cache it, so each cycle doesn't spend a request on it."""
    key = hashlib.sha256(resume_path.read_bytes() + focus.encode()).hexdigest()[:16]
    cache = _load(DATA / "profile.json", {})
    if cache.get("key") == key:
        return ResumeProfile(**cache["profile"])
    try:
        profile = ai.analyze_resume(llm, resume_text, focus)
    except ai.AIError:
        if "profile" in cache:  # e.g. today's AI limit is used up: the saved analysis is still good enough
            return ResumeProfile(**cache["profile"])
        raise
    _save(DATA / "profile.json", {"key": key, "profile": profile.model_dump()})
    return profile


def priority(job: Job, skills: list[str]) -> tuple:
    return scan_order(job.to_dict(), keyword_overlap(f"{job.title} {job.description}", skills))


def run(resume_path: Path, focus: str, per_cycle: int, top: int, min_score: int, include_remote: bool) -> dict:
    llm = ai.LLM(
        base_url=os.getenv("LLM_BASE_URL", ai.PRESETS["groq"][0]).strip(),
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        model=os.getenv("LLM_MODEL", ai.PRESETS["groq"][1]).strip(),
        batch_size=max(1, int(os.getenv("LLM_BATCH_SIZE", "3") or 3)),
    )
    if llm.configured:
        raise ai.AIError(llm.configured)
    resume_text = extract_text(resume_path.name, resume_path.read_bytes())
    profile = get_profile(llm, resume_path, resume_text, focus)

    core = normalize_keywords(profile.search_keywords + FOCUS_TITLES)
    found = search_all(normalize_keywords(core + HOUSTON_ONLY_TITLES), include_remote)
    found = [j for j in found if is_houston(j.location) or title_ok(j.title, core)]
    now = datetime.now().isoformat(timespec="minutes")
    seen: dict = _load(DATA / "seen.json", {})
    history = _load(DATA / "scan_history.json", [])
    # Jobs scored earlier: note they're still listed (filled jobs disappear from the boards), and
    # refresh sponsorship info from the FULL posting (history keeps only a shortened description).
    by_id = {j.id: j for j in found}
    for r in history:
        j = by_id.get(r["id"])
        if j:
            r["last_seen_open"] = now
            r["visa"], r["h1b_history"] = j.extra.get("visa", "unknown"), j.extra.get("h1b_history", 0)
    no_sponsor = [j for j in found if j.id not in seen and j.extra.get("visa") == "no"]
    new = [j for j in found if j.id not in seen and j.extra.get("visa") != "no"]  # H-1B needed: skip "no sponsorship"
    new.sort(key=lambda j: priority(j, profile.skills), reverse=True)
    batch = new[:per_cycle]

    ai_error = ""
    try:
        scores = ai.score_jobs(llm, resume_text, profile, batch, focus=focus) if batch else {}
    except ai.AIError as e:  # still save the refreshed listings / sponsorship info below
        scores, ai_error = {}, str(e)
    results = []
    for j in batch:
        s = scores.get(j.id)
        if not s:
            continue  # not scored (e.g. an error); try again next cycle
        seen[j.id] = {"first_seen": now, "score": s.score}
        r = {**j.to_dict(), **s.model_dump(), "scanned_at": now, "last_seen_open": now,
             "visa": j.extra.get("visa", "unknown"), "h1b_history": j.extra.get("h1b_history", 0)}
        r["description"] = j.description[:ai.MAX_DESC_CHARS]  # enough for cover letters; keeps the file small
        r["energy"] = is_energy(j.company, f"{j.title} {j.description}", s.domain_match)
        r["tags"] = tags_for(r)
        r["priority"] = priority_score(r, s.score)
        results.append(r)
    _save(DATA / "seen.json", seen)

    history.extend(results)
    _save(DATA / "scan_history.json", history)

    def rank(r):
        return r.get("priority", r["score"])

    good = sorted((r for r in results if r["score"] >= min_score), key=rank, reverse=True)
    today = now[:10]
    best_today = sorted((r for r in history if r["scanned_at"].startswith(today) and r["score"] >= min_score
                         and r.get("visa") != "no" and r.get("last_seen_open", now) == now),
                        key=rank, reverse=True)
    summary = {
        "time": now, "jobs_found": len(found), "new_unscored_before": len(new), "scored_now": len(results),
        "remaining_unscored": max(0, len(new) - len(results)), "ai_requests": llm.requests_made,
        "skipped_no_sponsorship": len(no_sponsor), "ai_error": ai_error,
        "top_new": good[:top], "best_today": best_today[:top],
    }
    _save(DATA / "reports" / f"{now.replace(':', '')}.json", summary)
    return summary


def to_markdown(s: dict) -> str:
    lines = [f"### Job scan {s['time'].replace('T', ' ')}",
             f"Searched {s['jobs_found']} relevant openings; scored {s['scored_now']} new ones "
             f"({s['remaining_unscored']} still queued for later cycles; {s['ai_requests']} AI requests)."
             + (f" Skipped {s['skipped_no_sponsorship']} new jobs whose postings rule out visa sponsorship."
                if s.get("skipped_no_sponsorship") else ""), ""]
    if s.get("ai_error"):
        lines.append(f"AI scoring stopped: {s['ai_error']} Listings and sponsorship info were still refreshed.")
    elif not s["top_new"]:
        lines.append("No new jobs above the score threshold this cycle.")
    for i, r in enumerate(s["top_new"], 1):
        lines += [
            f"**{i}. {r['title']} at {r['company']}** (fit {r['score']}, {r['verdict']}"
            + (f"; {', '.join(r.get('tags') or [])}" if r.get("tags") else "") + ")",
            f"- Location: {r['location']}" + (f" | posted {r['posted']}" if r.get("posted") else ""),
            f"- H-1B: {visa_label(r)}" + (f" ({r['h1b_history']} approved H-1B petitions FY2021-23)"
                                         if r.get("h1b_history") else ""),
            f"- Matching skills: {', '.join(r.get('matched_skills') or []) or 'n/a'}",
            f"- Domain: {r.get('domain_match') or 'n/a'}",
            f"- Why: {'; '.join(r['why'][:2])}",
            f"- Gaps: {'; '.join(r['gaps'][:2]) or 'none noted'}",
            f"- Apply: {r['apply_url'] or r['url']}",
            "",
        ]
    if s["best_today"]:
        lines.append("**Best of today so far:** " + "; ".join(
            f"{r['title']} at {r['company']} ({r['score']})" for r in s["best_today"][:5]))
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--resume", default=str(DATA / "resume.pdf"))
    ap.add_argument("--focus", default=DEFAULT_FOCUS)
    ap.add_argument("--per-cycle", type=int, default=15, help="new jobs to score per run")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--min-score", type=int, default=60)
    ap.add_argument("--houston-only", action="store_true", help="skip remote jobs")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    try:
        summary = run(Path(args.resume), args.focus, args.per_cycle, args.top, args.min_score, not args.houston_only)
    except (ai.AIError, FileNotFoundError, ValueError) as e:
        print(f"SCAN FAILED: {e}")
        return 1
    print(to_markdown(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
