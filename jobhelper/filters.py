"""Cheap, local filtering: is this job in Houston / remote-US, and is the title relevant?"""
from __future__ import annotations

import html
import re

US_MARKERS = re.compile(
    r"\b(us|u\.s\.?|usa|united states|north america|americas|nationwide)\b"
    r"|\b(tx|texas|california|new york|nyc|washington|colorado|illinois|massachusetts|georgia|florida|"
    r"north carolina|virginia|arizona|oregon|utah|minnesota|pennsylvania|ohio|michigan|new jersey)\b",
    re.I,
)
NON_US_MARKERS = re.compile(
    r"\b(canada|toronto|vancouver|montreal|uk|united kingdom|england|london|ireland|dublin|europe|emea|"
    r"apac|asia|india|bangalore|bengaluru|hyderabad|pune|germany|berlin|munich|france|paris|spain|madrid|"
    r"poland|warsaw|netherlands|amsterdam|portugal|lisbon|brazil|mexico|latam|argentina|colombia|"
    r"australia|sydney|japan|tokyo|singapore|korea|seoul|israel|tel aviv|uae|dubai|abu dhabi|philippines|"
    r"switzerland|zurich|sweden|stockholm|denmark|copenhagen|italy|romania|serbia|ukraine|czech|prague)\b",
    re.I,
)
HOUSTON = re.compile(
    r"\bhouston\b|\bthe woodlands\b|\bsugar land\b|\bpearland\b|\bbellaire\b"
    r"|\b(katy|spring|cypress|humble|tomball|conroe|baytown|pasadena|league city|missouri city|deer park|"
    r"la porte|channelview|friendswood|stafford|kingwood|webster)\s*,?\s*(tx|texas)\b",
    re.I,
)

# Titles that are clearly not individual-contributor engineering roles.
EXCLUDED_TITLE = re.compile(
    r"\b(manager|director|head of|vice president|vp|chief|recruit|recruiter|sales|account executive|"
    r"marketing|counsel|attorney|paralegal|accountant|designer)\b",
    re.I,
)

DEFAULT_KEYWORDS = [
    "data engineer", "ai engineer", "software engineer", "machine learning engineer", "ml engineer",
    "analytics engineer", "data platform", "backend engineer", "platform engineer", "software developer",
    "mlops", "applied ai", "big data", "etl developer", "cloud engineer",
]


def is_houston(location: str) -> bool:
    return bool(HOUSTON.search(location or ""))


OPEN_QUALIFIER = re.compile(r"\b(global|worldwide|anywhere|friendly|first)\b", re.I)
# Inside "Remote - X", only a whole-country (or Texas) X is open to a Houston resident.
US_COUNTRY = re.compile(r"\b(us|u\.s\.?|usa|united states|north america|americas|amer|nationwide|tx|texas)\b", re.I)


def is_remote_us(location: str, remote_flag: bool = False, country: str = "") -> bool:
    """True when the job is remote and open to people in the United States (including Houston)."""
    text = location or ""
    remote = remote_flag or bool(re.search(r"\bremote\b|\banywhere\b|\bdistributed\b", text, re.I))
    if not remote:
        return False
    if country:
        return country.strip().upper() in {"US", "USA", "UNITED STATES"}
    # "Remote - US", "Remote, Global" are open; "Remote - Seattle" means you must live near Seattle.
    qualifiers = re.findall(r"remote\s*[-,:(]\s*([^;|/)]+)", text, re.I)
    if qualifiers:
        return any(US_COUNTRY.search(q) or OPEN_QUALIFIER.search(q) or is_houston(q) for q in qualifiers)
    if US_MARKERS.search(text):
        return True
    if NON_US_MARKERS.search(text):
        return False
    return True  # plain "Remote" with no country given


def location_ok(
    location: str,
    include_remote: bool,
    remote_flag: bool = False,
    country: str = "",
    locations: list[str] | None = None,
) -> bool:
    if locations is not None:
        if not locations:
            return True
        text = f"{location or ''} {country or ''}"
        if remote_flag:
            text += " Remote"
        text = re.sub(r"\s+", " ", text).casefold()
        return any(
            re.sub(r"\s+", " ", target.strip()).casefold() in text
            for target in locations if target.strip()
        )
    if is_houston(location):
        return True
    return include_remote and is_remote_us(location, remote_flag, country)


def normalize_keywords(keywords: list[str]) -> list[str]:
    out = []
    for k in keywords:
        k = re.sub(r"\s+", " ", (k or "").strip().lower())
        if k and k not in out:
            out.append(k)
    return out


def title_ok(title: str, keywords: list[str]) -> bool:
    t = re.sub(r"[^a-z0-9/+ ]", " ", (title or "").lower())
    t = re.sub(r"\s+", " ", t)
    if EXCLUDED_TITLE.search(t):
        return False
    for k in keywords:
        words = k.split()
        if not words:
            continue
        # The phrase must appear as written ("data engineer"), or reversed the way job boards
        # often write it ("Engineer, Data Platform"). Scattered words don't count:
        # "Data Center Mechanical Engineer" is not a data engineer job.
        forms = [words] + ([words[::-1]] if len(words) == 2 else [])
        if any(re.search(r"\b" + r"\s+".join(map(re.escape, f)) + r"\b", t) for f in forms):
            return True
    return False


def html_to_text(raw: str) -> str:
    """Greenhouse returns HTML-escaped HTML; turn it into readable plain text."""
    text = html.unescape(html.unescape(raw or ""))
    text = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", text)
    text = re.sub(r"(?i)<\s*li[^>]*>", "- ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def keyword_overlap(description: str, skills: list[str]) -> int:
    """How many resume skills appear in the job text. Used to pick which jobs Claude scores first."""
    d = (description or "").lower()
    return sum(1 for s in skills if s and re.search(rf"(?<![a-z0-9]){re.escape(s.lower())}(?![a-z0-9])", d))
