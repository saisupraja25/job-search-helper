"""Fetch jobs from public job-board APIs (no HTML scraping, no logins)."""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable

import requests

from . import companies
from .filters import html_to_text, is_houston, is_remote_us, location_ok, title_ok
from .models import Job
from .visa import visa_info

log = logging.getLogger(__name__)

HEADERS = {"User-Agent": "job-search-helper/1.0 (personal job search)"}
TIMEOUT = 20


def _get_json(url: str, params: dict | None = None):
    try:
        r = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
        if r.status_code != 200:
            log.warning("GET %s -> HTTP %s", url, r.status_code)
            return None
        return r.json()
    except (requests.RequestException, ValueError) as e:
        log.warning("GET %s failed: %s", url, e)
        return None


# ---- Greenhouse ----------------------------------------------------------------------------


def fetch_greenhouse(
    slug: str, keywords: list[str], include_remote: bool, locations: list[str] | None = None
) -> list[Job]:
    data = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    if not data or "jobs" not in data:
        return []
    jobs = []
    for j in data["jobs"]:
        loc = (j.get("location") or {}).get("name", "")
        if not (title_ok(j.get("title", ""), keywords) and
                location_ok(loc, include_remote, locations=locations)):
            continue
        jobs.append(
            Job(
                id=f"greenhouse:{slug}:{j['id']}",
                title=j["title"].strip(),
                company=j.get("company_name") or slug,
                location=loc,
                url=j.get("absolute_url", ""),
                apply_url=j.get("absolute_url", ""),
                source="greenhouse",
                remote="remote" in loc.lower(),
                posted=(j.get("first_published") or j.get("updated_at") or "")[:10],
                extra={"board": slug, "gh_id": j["id"]},
            )
        )
    # The list endpoint has no descriptions; fetch them only for the jobs that passed the filters.
    for job in jobs:
        detail = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job.extra['gh_id']}")
        if detail:
            job.description = html_to_text(detail.get("content", ""))
    return jobs


# ---- Lever ---------------------------------------------------------------------------------


def fetch_lever(
    slug: str, keywords: list[str], include_remote: bool, locations: list[str] | None = None
) -> list[Job]:
    data = _get_json(f"https://api.lever.co/v0/postings/{slug}", {"mode": "json"})
    if not isinstance(data, list):
        return []
    jobs = []
    for j in data:
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or [cats.get("location") or ""]
        loc = " / ".join(l for l in locs if l)
        remote = (j.get("workplaceType") or "").lower() == "remote"
        if not title_ok(j.get("text", ""), keywords):
            continue
        if not location_ok(loc, include_remote, remote_flag=remote,
                           country=j.get("country", "") if remote else "", locations=locations):
            continue
        desc = "\n\n".join(
            p for p in [j.get("descriptionPlain", ""), *[
                f"{l.get('text', '')}:\n" + html_to_text(l.get("content", "")) for l in j.get("lists") or []
            ], j.get("additionalPlain", "")] if p
        )
        created = j.get("createdAt")
        jobs.append(
            Job(
                id=f"lever:{slug}:{j['id']}",
                title=j["text"].strip(),
                company=companies.NAMES.get(slug, slug.title()),
                location=loc + (" (Remote)" if remote and "remote" not in loc.lower() else ""),
                url=j.get("hostedUrl", ""),
                apply_url=j.get("applyUrl") or j.get("hostedUrl", ""),
                source="lever",
                remote=remote,
                description=desc.strip(),
                posted=datetime.fromtimestamp(created / 1000, timezone.utc).date().isoformat() if created else "",
            )
        )
    return jobs


# ---- Ashby ---------------------------------------------------------------------------------


def fetch_ashby(
    slug: str, keywords: list[str], include_remote: bool, locations: list[str] | None = None
) -> list[Job]:
    data = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    if not data or not data.get("jobs"):
        return []
    jobs = []
    for j in data["jobs"]:
        if j.get("isListed") is False or not title_ok(j.get("title", ""), keywords):
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        loc = " / ".join(l for l in locs if l)
        wt = (j.get("workplaceType") or "").lower()
        remote = wt == "remote" or (not wt and bool(j.get("isRemote")))
        country = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry", "") if remote else ""
        if not location_ok(loc, include_remote, remote_flag=remote, country=country, locations=locations):
            continue
        jobs.append(
            Job(
                id=f"ashby:{slug}:{j['id']}",
                title=j["title"].strip(),
                company=companies.NAMES.get(slug, slug.title()),
                location=loc + (" (Remote)" if remote and "remote" not in loc.lower() else ""),
                url=j.get("jobUrl", ""),
                apply_url=j.get("applyUrl") or j.get("jobUrl", ""),
                source="ashby",
                remote=remote,
                description=(j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", ""))).strip(),
                posted=(j.get("publishedAt") or "")[:10],
            )
        )
    return jobs


# ---- Workday (big Houston employers) -------------------------------------------------------

WORKDAY_PAGE = 20  # Workday's maximum page size
WORKDAY_MAX_JOBS = 400  # safety cap per employer


def _post_json(url: str, body: dict):
    try:
        r = requests.post(url, json=body, headers={**HEADERS, "Accept": "application/json"}, timeout=TIMEOUT)
        if r.status_code != 200:
            log.warning("POST %s -> HTTP %s", url, r.status_code)
            return None
        return r.json()
    except (requests.RequestException, ValueError) as e:
        log.warning("POST %s failed: %s", url, e)
        return None


def _walk_facets(facets, param=""):
    for f in facets or []:
        p = f.get("facetParameter", param)
        for v in f.get("values", []):
            if "values" in v:  # nested group
                yield from _walk_facets([v], p)
            else:
                yield p, v.get("descriptor", ""), v.get("id"), v.get("count") or 0


def houston_facet(facets) -> tuple[str, list[str]] | None:
    """Find the careers site's own location filter values for the Houston area.
    Sites name the filter differently ("locations", "locationHierarchy1", ...); we use one of them,
    because applying two location filters at once would require both to match."""
    by_param: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    for param, desc, vid, count in _walk_facets(facets):
        if "location" in param.lower() and vid and (is_houston(desc) or re.search(r"\bhouston\b", desc, re.I)
                                                    or desc.strip().lower() in {"the woodlands", "sugar land", "katy", "spring"}):
            by_param.setdefault(param, []).append(vid)
            counts[param] = counts.get(param, 0) + count
    if not by_param:
        return None
    best = max(by_param, key=lambda prm: counts[prm])  # the filter level that covers the most Houston jobs
    return best, by_param[best]


def location_facet(facets, locations: list[str]) -> tuple[str, list[str]] | None:
    """Find Workday location facet values matching any requested city, region, or country."""
    terms = {
        term
        for location in locations
        for term in (location.strip().lower(), location.split(",", 1)[0].strip().lower())
        if term
    }
    by_param: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    for param, desc, vid, count in _walk_facets(facets):
        description = desc.strip().lower()
        if "location" in param.lower() and vid and any(term in description for term in terms):
            by_param.setdefault(param, []).append(vid)
            counts[param] = counts.get(param, 0) + count
    if not by_param:
        return None
    best = max(by_param, key=lambda prm: counts[prm])
    return best, by_param[best]


def fetch_workday(
    entry: tuple, keywords: list[str], include_remote: bool, locations: list[str] | None = None
) -> list[Job]:
    """Fetch title-matching Workday postings, narrowing by matching location facets when available."""
    tenant, server, site, company = entry
    base = f"https://{tenant}.{server}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    first = _post_json(f"{api}/jobs", {"limit": 1, "offset": 0, "searchText": "", "appliedFacets": {}})
    facet = houston_facet((first or {}).get("facets")) if locations is None \
        else location_facet((first or {}).get("facets"), locations)
    if locations is None and not facet:
        log.info("%s: no Houston location on its careers site", company)
        return []
    applied_facets = {facet[0]: facet[1]} if facet else {}
    candidates: dict[str, dict] = {}
    offset, total = 0, None
    while offset < WORKDAY_MAX_JOBS and (total is None or offset < total):
        data = _post_json(f"{api}/jobs", {"limit": WORKDAY_PAGE, "offset": offset, "searchText": "",
                                          "appliedFacets": applied_facets})
        postings = (data or {}).get("jobPostings") or []
        if total is None:
            total = (data or {}).get("total") or 0
        for p in postings:
            if p.get("externalPath") and title_ok(p.get("title", ""), keywords):
                candidates[p["externalPath"]] = p
        if len(postings) < WORKDAY_PAGE:
            break
        offset += WORKDAY_PAGE

    jobs = []
    for path, p in candidates.items():
        info = ((_get_json(f"{api}{path}") or {}).get("jobPostingInfo")) or {}
        if not info:
            continue
        locs = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
        loc = " / ".join(l for l in locs if l)
        remote = "remote" in (info.get("remoteType") or "").lower() or "remote" in loc.lower()
        if locations is None and not is_houston(loc):
            loc = f"Houston area, TX / {loc}"  # matched the site's Houston filter (e.g. "TX Houston - Tower")
        if not location_ok(loc, include_remote, remote_flag=remote, locations=locations):
            continue
        url = info.get("externalUrl") or f"{base}/{site}{path}"
        jobs.append(
            Job(
                id=f"workday:{tenant}:{info.get('jobReqId') or path.rsplit('_', 1)[-1]}",
                title=info.get("title") or p.get("title", ""),
                company=company,
                location=loc,
                url=url,
                apply_url=url.rstrip("/") + "/apply",
                source="workday",
                remote=remote,
                description=html_to_text(info.get("jobDescription", "")),
                posted=(info.get("startDate") or "")[:10],
            )
        )
    return jobs


# ---- Hacker News "Who is hiring?" (monthly thread, mostly startups) -------------------------

HN_API = "https://hn.algolia.com/api/v1"
URL_RE = re.compile(r"https?://[^\s|<>\"]+")


def fetch_hn(
    keywords: list[str],
    include_remote: bool,
    threads: int = 2,
    locations: list[str] | None = None,
) -> list[Job]:
    """Startup job posts from the latest monthly "Ask HN: Who is hiring?" threads, via the public
    Hacker News search API. Posts start with a header like "Company | Role | Location | VISA | link"."""
    hits = _get_json(f"{HN_API}/search_by_date", {"tags": "story,author_whoishiring", "hitsPerPage": 6})
    ids = [h["objectID"] for h in (hits or {}).get("hits", [])
           if "who is hiring" in (h.get("title") or "").lower()][:threads]
    jobs = []
    for sid in ids:
        for c in ((_get_json(f"{HN_API}/items/{sid}") or {}).get("children") or []):
            raw = c.get("text") or ""
            header = html_to_text(re.split(r"(?i)<p>", raw, maxsplit=1)[0]).replace("\n", " ")
            parts = [x.strip() for x in header.split("|") if x.strip()]
            if len(parts) < 3:
                continue
            roles = [x for x in parts[1:] if title_ok(x, keywords)]
            if not roles:
                continue
            remote_parts = [x for x in parts[1:] if re.search(r"\bremote\b", x, re.I)]
            if locations is None:
                matched_location = is_houston(header) or (
                    include_remote and any(is_remote_us(x) for x in remote_parts)
                )
            else:
                matched_location = location_ok(
                    header, include_remote, remote_flag=bool(remote_parts), locations=locations
                )
            if not matched_location:
                continue
            loc_parts = [x for x in parts[1:] if is_houston(x) or re.search(
                r"\b(remote|onsite|on-site|hybrid)\b", x, re.I
            )]
            if locations:
                loc_parts = [x for x in parts[1:] if any(
                    target.casefold() in x.casefold() for target in locations
                )]
            links = URL_RE.findall(header)
            post_url = f"https://news.ycombinator.com/item?id={c['id']}"
            jobs.append(Job(
                id=f"hn:{c['id']}",
                title=roles[0][:120],
                company=re.sub(r"\s+", " ", parts[0])[:80],
                location=(" / ".join(loc_parts) or "See post")[:160],
                url=post_url,
                apply_url=links[0] if links else post_url,
                source="hacker news",
                remote=bool(remote_parts),
                description=html_to_text(raw),
                posted=(c.get("created_at") or "")[:10],
                extra={"startup": True},
            ))
    return jobs


# ---- Orchestration -------------------------------------------------------------------------


def _dedupe(jobs: list[Job]) -> list[Job]:
    seen: dict[tuple[str, str, str], Job] = {}
    for j in jobs:
        key = (j.company.lower().strip(), j.title.lower().strip(), j.location.lower().strip())
        # Duplicate board entries collapse, but distinct locations remain separate openings.
        if key not in seen or len(j.description) > len(seen[key].description):
            seen[key] = j
    return list(seen.values())


def _tasks() -> list[tuple]:
    """Every job board to check, as (fetch function, its argument, display name)."""
    return (
        [(fetch_workday, e, e[3]) for e in companies.WORKDAY]
        + [(fetch_greenhouse, s, s) for s in companies.GREENHOUSE]
        + [(fetch_lever, s, s) for s in companies.LEVER]
        + [(fetch_ashby, s, s) for s in companies.ASHBY]
        + [(lambda _arg, kw, rem, loc=None: fetch_hn(kw, rem, locations=loc),
            None, "Hacker News Who is hiring")]
    )


def _run(
    tasks: list[tuple],
    keywords: list[str],
    include_remote: bool,
    progress: Callable[[float, str], None] | None = None,
    locations: list[str] | None = None,
) -> list[Job]:
    found: list[Job] = []

    def run(task):
        fn, arg, _name = task
        try:
            return fn(arg, keywords, include_remote) if locations is None \
                else fn(arg, keywords, include_remote, locations)
        except Exception:  # one broken board must never stop the whole search
            log.exception("Failed to fetch %s board %s", getattr(fn, "__name__", "?"), _name)
            return []

    with ThreadPoolExecutor(max_workers=8) as pool:
        for done, (task, jobs) in enumerate(zip(tasks, pool.map(run, tasks)), start=1):
            found.extend(jobs)
            if progress:
                progress(done / len(tasks), f"Checked {task[2]} ({len(found)} matching jobs so far)")
    return found


def _enrich(jobs: list[Job]) -> list[Job]:
    for j in jobs:
        slug = j.id.split(":")[1] if j.id.count(":") >= 2 else ""
        if slug in companies.STARTUPS:
            j.extra["startup"] = True
        j.extra.update(visa_info(j.company, j.description))  # H-1B: what the posting says + employer history
    return jobs


def search_all(
    keywords: list[str],
    include_remote: bool = True,
    progress: Callable[[float, str], None] | None = None,
    locations: list[str] | None = None,
) -> list[Job]:
    return _enrich(_dedupe(_run(_tasks(), keywords, include_remote, progress, locations)))


def search_part(
    keywords: list[str],
    include_remote: bool,
    part: int,
    parts: int,
    locations: list[str] | None = None,
) -> list[Job]:
    """One slice of the boards (every `parts`-th one, so slow Workday sites are spread out), so a search
    can run as several short requests. The caller merges the slices and removes duplicates."""
    if not 0 <= part < parts:
        raise ValueError("part out of range")
    return _enrich(_run(_tasks()[part::parts], keywords, include_remote, locations=locations))
