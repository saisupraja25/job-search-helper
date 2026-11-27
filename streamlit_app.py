"""Job Search Helper: upload your resume, find matching Houston / remote-US jobs, apply faster.

Run with:  streamlit run streamlit_app.py
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from jobhelper import llm as ai
from jobhelper.filters import DEFAULT_KEYWORDS, is_houston, keyword_overlap, normalize_keywords
from jobhelper.models import Job, ResumeProfile
from jobhelper.priority import priority_score, scan_order, tags_for
from jobhelper.resume import ResumeError, extract_text
from jobhelper.sources import search_all
from jobhelper.tracker import STATUSES, Tracker
from jobhelper.visa import visa_label

load_dotenv(Path(__file__).resolve().parent / ".env")  # works no matter which folder you start it from
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

st.set_page_config(page_title="Job Search Helper", page_icon="💼", layout="wide")
ss = st.session_state
ss.setdefault("letters", {})
tracker = Tracker()

# One AI connection, used for everything in the app (see README for free providers).
if "llm" not in ss:
    ss.llm = ai.LLM(
        base_url=os.getenv("LLM_BASE_URL", ai.PRESETS["groq"][0]).strip(),
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        model=os.getenv("LLM_MODEL", ai.PRESETS["groq"][1]).strip(),
        batch_size=max(1, int(os.getenv("LLM_BATCH_SIZE", "3") or 3)),
    )
llm: ai.LLM = ss.llm


@st.cache_data(ttl=3600, show_spinner=False)
def cached_search(keywords: tuple[str, ...], include_remote: bool) -> list[dict]:
    return [j.to_dict() for j in search_all(list(keywords), include_remote)]


# ---- Sidebar ---------------------------------------------------------------------------------
with st.sidebar:
    st.header("Settings")
    problem = llm.configured
    if problem:
        st.error(f"AI not set up: {problem}. See README, then restart the app.")
    else:
        st.success(f"AI: {llm.model}")
        st.caption(f"via {llm.base_url}")

    roles = st.text_input("Roles you want", "AI Data Engineer, Software Engineer, Data Engineer, Machine Learning Engineer")
    include_remote = st.checkbox("Also include remote jobs open to US candidates", value=True)
    max_jobs = st.slider("How many jobs should the AI score?", 3, 45, 15, step=3,
                         help="Free AI tiers limit requests per minute and per day. "
                              f"Scoring {llm.batch_size} jobs per request, 15 jobs uses about {-(-15 // llm.batch_size)} requests.")
    min_score = st.slider("Hide jobs scoring below", 0, 100, 50)
    st.caption(f"AI requests this session: {llm.requests_made}")

st.title("💼 Job Search Helper")
st.write("Upload your resume. I'll find matching jobs in **Houston, TX**"
         + (" and **remote US**" if include_remote else "")
         + ", rank them by how well you fit, and draft a cover letter for each one you choose.")

tab_hourly, tab_search, tab_apps = st.tabs(["⏰ Hourly matches", "🔎 Find jobs", "📋 My applications"])

DATA = Path(__file__).resolve().parent / "data"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


@st.cache_data(show_spinner=False)
def _scan_resume(mtime: float) -> str:
    return extract_text("resume.pdf", (DATA / "resume.pdf").read_bytes())


@st.fragment(run_every="5m")  # picks up new hourly scan results without you reloading the page
def hourly_matches():
    history = _read_json(DATA / "scan_history.json", [])
    if not history:
        st.info("No scan results yet. The hourly scan saves its matches here; you can also run "
                "`.venv/bin/python scan.py` in Terminal.")
        return
    applied = tracker.load()
    last = max(r["scanned_at"] for r in history)
    st.caption(f"Last scan: {last.replace('T', ' ')}  ·  {len(history)} jobs scored so far  ·  "
               "this list refreshes itself every 5 minutes. Ranked by your preferences: "
               "Houston, then H-1B sponsorship, oil & gas / energy, AI-LLM and data engineering; "
               "ML-research-heavy roles lower. Jobs whose posting rules out visa sponsorship are hidden.")

    f1, f2, f3, f4, f5 = st.columns([1, 1, 1, 1, 2])
    houston_only = f1.checkbox("Houston only", key="h_hou")
    energy_only = f2.checkbox("Oil & gas / energy only", key="h_en")
    hide_applied = f3.checkbox("Hide applied", value=True, key="h_app")
    today_only = f4.checkbox("Today only", value=False, key="h_today")
    min_fit = f5.slider("Minimum fit score", 0, 100, 55, key="h_min")
    g1, g2, g3, g4 = st.columns([1, 1, 1, 2])
    sponsor_only = g1.checkbox("Known H-1B sponsors only", key="h_vis",
                               help="The posting offers sponsorship, or the employer had H-1B petitions approved "
                                    "in FY2021-2023 (USCIS H-1B Employer Data Hub).")
    startup_only = g2.checkbox("Startups only", key="h_st")
    hide_closed = g3.checkbox("Hide jobs no longer listed", value=True, key="h_cl",
                              help="Jobs the latest scan didn't find on the company's board anymore (usually filled).")

    rows = []
    for r in history:
        r = dict(r)
        r["tags"] = tags_for(r)  # recompute so older results follow your current preferences
        r["priority"] = priority_score(r, r["score"])
        if r["score"] < min_fit or (hide_applied and r["id"] in applied) or "No sponsorship" in r["tags"]:
            continue
        r["closed"] = r.get("last_seen_open", last) < last
        if hide_closed and r["closed"]:
            continue
        if sponsor_only and not ({"Sponsors visa", "Sponsored H-1B before"} & set(r["tags"])):
            continue
        if startup_only and "Startup" not in r["tags"]:
            continue
        if houston_only and "Houston" not in r["tags"]:
            continue
        if energy_only and "Oil & Gas / Energy" not in r["tags"]:
            continue
        if today_only and not r["scanned_at"].startswith(last[:10]):
            continue
        rows.append(r)
    rows.sort(key=lambda r: (r["priority"], r["score"]), reverse=True)
    st.markdown(f"**{len(rows)} jobs to review**, best first")

    for r in rows[:60]:
        new = r["scanned_at"] == last
        badges = " ".join(f"`{t}`" for t in r["tags"])
        closed = "⚠️ no longer listed · " if r["closed"] else ""
        with st.expander(f"{'🆕 ' if new else ''}{closed}{r['priority']} · {r['title']} · {r['company']} · {r['location'][:60]}"):
            st.markdown(f"Fit **{r['score']}** ({r['verdict']}) · priority **{r['priority']}** · {badges}"
                        + (f" · posted {r['posted']}" if r.get("posted") else "") + f" · via {r['source'].title()}")
            hist = r.get("h1b_history") or 0
            st.markdown(f"**H-1B:** {visa_label(r)}"
                        + (f" · employer had {hist} H-1B petitions approved in FY2021-2023" if hist else "")
                        + ("" if r.get("visa") == "yes" else " · confirm with the recruiter before investing time"))
            if r.get("matched_skills"):
                st.markdown("**Your matching skills:** " + ", ".join(r["matched_skills"]))
            if r.get("domain_match"):
                st.markdown(f"**Domain fit:** {r['domain_match']}")
            st.markdown("**Why you fit**\n" + "\n".join(f"- {x}" for x in r["why"]))
            if r["gaps"]:
                st.markdown("**Gaps to address**\n" + "\n".join(f"- {x}" for x in r["gaps"]))
            st.markdown(f"**Resume tip:** {r['resume_tip']}")
            b1, b2, b3 = st.columns(3)
            b1.link_button("Open & apply ↗", r["apply_url"] or r["url"], use_container_width=True)
            if b2.button("Write cover letter", key="hcl" + r["id"], use_container_width=True):
                prof = _read_json(DATA / "profile.json", {}).get("profile")
                if not prof or not (DATA / "resume.pdf").exists() or llm.configured:
                    st.error("Cover letters need the AI key in .env and a completed scan (data/profile.json).")
                else:
                    with st.spinner("Writing..."):
                        try:
                            resume_text = _scan_resume((DATA / "resume.pdf").stat().st_mtime)
                            job = Job(**{k: r[k] for k in ("id", "title", "company", "location", "url",
                                                           "apply_url", "source", "remote", "description", "posted")})
                            ss.letters[r["id"]] = ai.cover_letter(llm, resume_text, ResumeProfile(**prof), job)
                        except ai.AIError as e:
                            st.error(str(e))
            if r["id"] in applied:
                b3.button(f"Status: {applied[r['id']]['status']}", key="hst" + r["id"], disabled=True,
                          use_container_width=True)
            elif b3.button("I applied ✓", key="hap" + r["id"], use_container_width=True):
                tracker.mark(r, "Applied")
                st.rerun(scope="fragment")
            if r["id"] in ss.letters:
                st.text_area("Cover letter (review and edit before sending)", ss.letters[r["id"]], height=320,
                             key="htxt" + r["id"])


with tab_hourly:
    hourly_matches()

# ---- Step 1: resume --------------------------------------------------------------------------
with tab_search:
    st.subheader("1. Upload your resume")
    up = st.file_uploader("PDF, Word (.docx) or text file", type=["pdf", "docx", "txt"])
    st.caption("Your resume text is sent only to the AI provider you set in .env, to be analyzed. "
               "This app doesn't store it.")

    if up is not None and ss.get("resume_name") != up.name + str(up.size):
        # New file: reset everything that depended on the old resume.
        for k in ("profile", "jobs", "scores"):
            ss.pop(k, None)
        ss.letters = {}
        try:
            ss.resume_text = extract_text(up.name, up.getvalue())
            if not ss.resume_text:
                raise ResumeError("No text could be read from this file. If it's a scanned PDF, please upload the "
                                  "Word (.docx) version, or a PDF saved from Word or Google Docs.")
            ss.resume_name = up.name + str(up.size)
        except ResumeError as e:
            st.error(str(e))
            ss.pop("resume_name", None)

    if ss.get("resume_name") and not ss.get("profile"):
        if problem:
            st.warning("The AI isn't set up yet; see the red box in the sidebar.")
        elif st.button("Analyze my resume", type="primary"):
            with st.spinner("Reading your resume..."):
                try:
                    ss.profile = ai.analyze_resume(llm, ss.resume_text, roles)
                    st.rerun()
                except ai.AIError as e:
                    st.error(str(e))

    # ---- Step 2: profile + search ----------------------------------------------------------
    profile = ss.get("profile")
    if profile:
        st.subheader("2. Your profile")
        c1, c2 = st.columns([2, 1])
        with c1:
            st.markdown(f"**{profile.name or 'Candidate'}**: {profile.headline}")
            st.write(profile.summary)
            st.markdown("**Strengths:** " + "; ".join(profile.strengths))
        with c2:
            st.metric("Experience", f"{profile.years_experience:g} yrs", profile.seniority.replace("_", " "))
            st.markdown("**Skills:** " + ", ".join(profile.skills[:25]))

        suggested = normalize_keywords(profile.search_keywords + roles.split(","))
        kw_text = st.text_input("Job titles to search for (comma separated, edit freely)", ", ".join(suggested))
        keywords = normalize_keywords(kw_text.split(",")) or DEFAULT_KEYWORDS

        if st.button("Find matching jobs", type="primary"):
            bar = st.progress(0.0, "Searching job boards...")
            with st.spinner("Searching about 180 company job boards plus Hacker News startup posts (about a minute)..."):
                found = [Job(**d) for d in cached_search(tuple(keywords), include_remote)]
                found = [j for j in found if j.extra.get("visa") != "no"]  # you need H-1B sponsorship
            if not found:
                bar.empty()
                st.warning("No matching jobs found. Try adding more job titles, or turn on remote jobs.")
            else:
                # Score first: Houston, H-1B sponsors, oil & gas, AI-LLM / data roles, then most skills mentioned.
                found.sort(key=lambda j: scan_order(j.to_dict(), keyword_overlap(j.title + " " + j.description,
                                                                                  profile.skills)), reverse=True)
                to_score = found[:max_jobs]
                status = st.empty()
                llm.on_wait = lambda secs, why: status.info(f"{why} {secs:.0f} seconds (normal on free tiers)...")
                bar.progress(0.0, f"Found {len(found)} jobs. The AI is scoring the top {len(to_score)}...")
                try:
                    scores = ai.score_jobs(llm, ss.resume_text, profile, to_score,
                                           progress=lambda p, msg: (status.empty(), bar.progress(min(p, 1.0), msg)))
                    ss.jobs = {j.id: j.to_dict() for j in to_score}
                    ss.scores = {k: v.model_dump() for k, v in scores.items()}
                    ss.total_found = len(found)
                    st.rerun()
                except ai.AIError as e:
                    bar.empty()
                    status.empty()
                    st.error(str(e))
                finally:
                    llm.on_wait = None

    # ---- Step 3: results -------------------------------------------------------------------
    if ss.get("scores"):
        applied = tracker.load()
        ranked = sorted(ss.scores.values(), key=lambda s: s["score"], reverse=True)
        shown = [s for s in ranked if s["score"] >= min_score and s["job_id"] in ss.jobs]
        st.subheader(f"3. Your best matches ({len(shown)} shown)")
        st.caption(f"Found {ss.total_found} relevant openings; the AI scored the {len(ss.jobs)} that best match your "
                   "skills. Lower 'Hide jobs scoring below' to see more, or raise 'How many jobs' and search again.")

        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["score", "verdict", "title", "company", "location", "apply_url", "why", "gaps"])
        for s in ranked:
            j = ss.jobs.get(s["job_id"])
            if j:
                w.writerow([s["score"], s["verdict"], j["title"], j["company"], j["location"], j["apply_url"],
                            " | ".join(s["why"]), " | ".join(s["gaps"])])
        st.download_button("Download all results (CSV for Excel)", buf.getvalue(), "job_matches.csv", "text/csv")

        for s in shown:
            j = ss.jobs[s["job_id"]]
            done = j["id"] in applied
            icon = "✅" if done else ("🟢" if s["score"] >= 80 else "🟡" if s["score"] >= 60 else "🟠")
            with st.expander(f"{icon} {s['score']}  ·  {j['title']}  ·  {j['company']}  ·  {j['location']}"):
                st.markdown(f"**{s['verdict']}**" + (f"  ·  posted {j['posted']}" if j.get("posted") else "")
                            + f"  ·  via {j['source'].title()}  ·  H-1B: {visa_label(j.get('extra') or {})}")
                st.markdown("**Why you fit**\n" + "\n".join(f"- {x}" for x in s["why"]))
                if s["gaps"]:
                    st.markdown("**Gaps to address**\n" + "\n".join(f"- {x}" for x in s["gaps"]))
                st.markdown(f"**Resume tip:** {s['resume_tip']}")

                b1, b2, b3 = st.columns(3)
                b1.link_button("Open & apply ↗", j["apply_url"] or j["url"], use_container_width=True)
                if b2.button("Write cover letter", key="cl" + j["id"], use_container_width=True):
                    with st.spinner("Writing..."):
                        try:
                            ss.letters[j["id"]] = ai.cover_letter(llm, ss.resume_text, profile, Job(**j))
                        except ai.AIError as e:
                            st.error(str(e))
                if done:
                    b3.button(f"Status: {applied[j['id']]['status']}", key="st" + j["id"], disabled=True,
                              use_container_width=True)
                elif b3.button("I applied ✓", key="ap" + j["id"], use_container_width=True):
                    tracker.mark(j, "Applied")
                    st.rerun()
                if j["id"] in ss.letters:
                    st.text_area("Cover letter (review and edit before sending)", ss.letters[j["id"]], height=320,
                                 key="txt" + j["id"])

# ---- Applications tab ------------------------------------------------------------------------
with tab_apps:
    apps = tracker.load()
    if not apps:
        st.info("Jobs you mark as applied will show up here so you can track interviews and follow-ups.")
    for jid, a in sorted(apps.items(), key=lambda kv: kv[1].get("applied_on", ""), reverse=True):
        c1, c2, c3 = st.columns([4, 2, 1])
        c1.markdown(f"**{a['title']}** at {a['company']}  \n{a.get('location', '')}  ·  applied {a['applied_on']}"
                    + (f"  ·  [posting]({a['url']})" if a.get("url") else ""))
        new = c2.selectbox("Status", STATUSES, index=STATUSES.index(a["status"]), key="sel" + jid,
                           label_visibility="collapsed")
        if new != a["status"]:
            tracker.mark({"id": jid, **a}, new)
            st.rerun()
        if c3.button("Remove", key="rm" + jid):
            tracker.remove(jid)
            st.rerun()
