"""H-1B visa sponsorship: what the posting says, and whether the employer has sponsored before.

Two signals:
  1. The job text. "Will not sponsor", "must be a US citizen" or "security clearance required"
     mean the job is closed to someone who needs H-1B. "Visa sponsorship available" means it's open.
  2. Employer history from the USCIS H-1B Employer Data Hub (public government data, fiscal
     years 2021-2023). An employer with approved H-1B petitions has sponsored before, so asking
     is reasonable even when the posting says nothing.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

import requests

log = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent.parent / "data"
SPONSORS_FILE = DATA / "h1b_sponsors.json"
# A copy shipped with the code, so the web version never has to download the USCIS files.
BUNDLED_FILE = Path(__file__).resolve().parent / "h1b_sponsors.json"
USCIS_URL = "https://www.uscis.gov/sites/default/files/document/data/h1b_datahubexport-{year}.csv"
USCIS_YEARS = (2021, 2022, 2023)

# Checked before YES, because "will not sponsor" also contains "sponsor".
NO_SPONSOR = re.compile(
    r"(not|unable to|cannot|can't|won't|will not|does not|do not|doesn't|don't|no longer|isn't|is not|are not)"
    r"\s+(be\s+)?(able\s+to\s+)?(currently\s+)?(provide|offer|sponsor|support|consider)\w*[^.\n]{0,60}"
    r"(visa|sponsorship|h-?1b|immigration)"
    r"|(visa|immigration|h-?1b)\s+sponsorship\s+(is\s+)?(not|un)\s*available"
    r"|sponsorship\s+(is\s+)?not\s+(available|offered|provided)"
    r"|\bno\s+(visa\s+|h-?1b\s+)?sponsorship"
    r"|without\s+(the\s+)?(need\s+for\s+|requiring\s+)?(current\s+or\s+future\s+|future\s+)?"
    r"(employer\s+|company\s+|visa\s+)?sponsorship"
    r"|(must|required\s+to)\s+be\s+(a\s+)?(u\.?s\.?|united\s+states)\s+citizen"
    r"|(u\.?s\.?|united\s+states)\s+citizenship\s+(is\s+)?required"
    r"|(active|current|secret|top\s+secret|ts/sci)\s+(security\s+)?clearance\s+(is\s+)?required"
    r"|(must|required\s+to)\s+(hold|have|obtain|possess)\s+(an?\s+)?(active\s+)?(secret|top\s+secret|ts/sci|security)\s+clearance"
    r"|(green\s+card|permanent\s+resident)s?\s+(holders?\s+)?only",
    re.I,
)
YES_SPONSOR = re.compile(
    r"(visa|h-?1b|immigration)\s+sponsorship\s+(is\s+)?(available|offered|provided|possible|supported)"
    r"|(will|can|able\s+to|happy\s+to|do|does|may)\s+(provide\s+|offer\s+)?sponsor"
    r"|sponsorship\s+(is\s+)?(available|offered|provided)"
    r"|h-?1b\s+(transfers?|sponsorship)\s+(welcome|ok|accepted|supported|available)"
    r"|\bvisa\s+sponsorship\b(?!\s+(is\s+)?(not|un))"
    r"|\|\s*visa\s*(\||$)",  # Hacker News "Who is hiring" header convention: "... | VISA | ..."
    re.I | re.M,
)

_SUFFIXES = {
    "inc", "incorporated", "llc", "l", "p", "lp", "llp", "ltd", "limited", "corp", "corporation", "co", "company",
    "plc", "na", "n", "a", "pc", "the", "usa", "us", "america", "americas", "holdings", "group", "international",
    "technologies", "technology", "labs", "lab", "software", "systems", "services", "solutions",
}


# Job-board name -> the employer's legal name(s) in USCIS data (after normalize_company), where they differ.
ALIASES = {
    "shell": ["shell exploration and production", "shell global", "shell information technology inter", "shell oil"],
    "halliburton": ["halliburton energy", "halliburton"],
    "enbridge": ["enbridge employee"],
    "aig": ["aig employee", "aig claims"],
    "anthropic": ["anthropic pbc", "anthropic pbc d b a anthropic", "anthropic pbc dba anthropic"],
    "cresta": ["cresta intelligence"],
    "span": ["span io"],
    "lunar": ["lunar energy"],
    "lunarenergy": ["lunar energy"],
    "crusoe": ["crusoe energy"],
    "abridge": ["abridge ai"],
    "ramp": ["ramp", "ramp business"],
    "linear": ["linear orbit"],  # Linear (the software company); plain "linear" is someone else
    "formenergy": ["form energy"],
    "c3iot": ["c3 ai"],
    "togetherai": ["together computer", "together"],
    "together ai": ["together computer", "together"],
}


def normalize_company(name: str) -> str:
    words = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower().replace("&", " and ")).split()
    if words and words[0] == "the":
        words = words[1:]
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


def posting_status(text: str) -> str:
    """'no' (posting rules out sponsorship), 'yes' (offers it) or 'unknown' (doesn't say)."""
    t = text or ""
    if NO_SPONSOR.search(t):
        return "no"
    if YES_SPONSOR.search(t):
        return "yes"
    return "unknown"


def build_sponsor_list(years=USCIS_YEARS) -> dict[str, int]:
    """Download the public USCIS data once and keep only employer name -> approved H-1B petitions."""
    approvals: dict[str, int] = {}
    for year in years:
        try:
            r = requests.get(USCIS_URL.format(year=year), timeout=60,
                             headers={"User-Agent": "Mozilla/5.0 (job-search-helper)"})
            r.raise_for_status()
        except requests.RequestException as e:
            log.warning("USCIS H-1B data for FY%s unavailable: %s", year, e)
            continue
        for row in csv.DictReader(io.StringIO(r.content.decode("utf-8", "replace"))):
            name = normalize_company(row.get("Employer") or "")
            if not name:
                continue
            n = sum(int(row.get(k) or 0) for k in ("Initial Approval", "Continuing Approval")
                    if (row.get(k) or "0").strip().isdigit())
            approvals[name] = approvals.get(name, 0) + n
    approvals = {k: v for k, v in approvals.items() if v > 0}
    if approvals:
        try:
            DATA.mkdir(parents=True, exist_ok=True)
            SPONSORS_FILE.write_text(json.dumps({"years": list(years), "approvals": approvals}))
        except OSError as e:  # read-only disk (e.g. a hosted server): keep the list in memory only
            log.warning("Could not save H-1B sponsor list: %s", e)
    return approvals


@lru_cache(maxsize=1)
def sponsor_list() -> dict[str, int]:
    for path in (SPONSORS_FILE, BUNDLED_FILE):
        try:
            return json.loads(path.read_text())["approvals"]
        except (OSError, json.JSONDecodeError, KeyError):
            continue
    return build_sponsor_list()


def past_h1b_approvals(company: str) -> int:
    """Approved H-1B petitions for this employer in FY2021-2023 (0 if none found)."""
    name = normalize_company(company)
    if not name:
        return 0
    data = sponsor_list()
    # Exact names only: a loose prefix match would credit "Williams" with Williams College's visas.
    return sum(data.get(n, 0) for n in ALIASES.get(name, [name]))


def visa_info(company: str, text: str) -> dict:
    status = posting_status(text)
    return {"visa": status, "h1b_history": past_h1b_approvals(company)}


def visa_label(job: dict) -> str:
    """Short badge for the UI and scan report."""
    if job.get("visa") == "no":
        return "No sponsorship"
    if job.get("visa") == "yes":
        return "Sponsors visa"
    if job.get("h1b_history", 0) > 0:
        return "Sponsored H-1B before"
    return "Sponsorship unknown"
