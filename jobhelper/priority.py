"""Your job preferences, in one place, used by both the hourly scan and the web page.

Order of preference:
  1. Houston-area jobs
  2. Oil & gas / energy companies or domains
  3. AI engineering on LLM applications (RAG, agents, GenAI), and data engineering
  4. General software engineering
Heavily ML-research / model-training roles are moved down.
H-1B sponsorship is required: jobs that rule it out are hidden, and employers who sponsor move up.
"""
from __future__ import annotations

import re

from .filters import is_houston
from .visa import visa_info, visa_label

FOCUS = ("Top priority: Houston, Texas roles, especially at oil & gas / energy companies. "
         "Preferred work: AI engineering on LLM applications (RAG, agents, GenAI, LLM APIs) and data engineering "
         "(pipelines, Databricks, Spark, SQL, cloud data platforms); software engineering roles are also good. "
         "De-prioritize roles centered on ML research, model training, recommendation/ranking or computer vision. "
         "The candidate needs H-1B visa sponsorship: treat 'no sponsorship', US-citizen-only or security-clearance "
         "requirements as a disqualifying gap.")

# Job titles every scan searches for, on top of the ones read from your resume(s).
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

ENERGY_COMPANIES = {
    "chevron", "baker hughes", "shell", "conocophillips", "kbr", "enbridge", "williams", "fervo energy",
    "halliburton", "slb", "schlumberger", "exxonmobil", "bp", "occidental", "phillips 66", "eog resources",
    "cheniere", "kinder morgan", "nov", "technipfmc", "oceaneering", "apa", "hess", "marathon", "valero",
    "enterprise products", "targa", "plains", "nrg", "centerpoint", "sempra", "lyondellbasell", "chord energy",
    # energy-tech startups / industrial AI for oil & gas
    "cognite", "kpler", "rigup", "workrise", "tagup", "amperon", "voltus", "arcadia", "form energy", "quaise",
    "quaise energy", "lunar energy", "kraken technologies",
}
ENERGY_TERMS = re.compile(
    # "upstream"/"downstream"/"utility" are left out: they are everyday data-pipeline words.
    r"\b(oil|natural gas|oil and gas|oil & gas|o&g|midstream|drilling|reservoir|subsurface|"
    r"lng|refin(ery|ing)|petroleum|petrochemical|oilfield|wellsite|well construction|e&p|exploration and production|"
    r"hydrocarbons?|geothermal|energy (company|industry|sector|transition)|electric utilit(y|ies)|seismic|production engineering)\b",
    re.I,
)
AI_LLM = re.compile(r"\b(llms?|large language models?|genai|gen ai|generative ai|rag|retrieval[- ]augmented|agents?|"
                    r"agentic|langchain|langgraph|llamaindex|openai|prompt engineering|vector (db|database|search)|"
                    r"embeddings?|ai engineer|ai developer|applied ai|ai/ml)\b", re.I)
DATA_ENG = re.compile(r"\b(data engineer\w*|data platform|data pipelines?|etl|elt|databricks|spark|pyspark|airflow|dbt|"
                      r"snowflake|data warehouse|lakehouse|analytics engineer)\b", re.I)
ML_HEAVY_TITLE = re.compile(r"\b(machine learning|ml|research|scientist|deep learning|computer vision|perception|"
                            r"ranking|recommendation|recsys|model training)\b", re.I)
LLM_TITLE = re.compile(r"\b(llm|genai|gen ai|generative|ai engineer|agent\w*|applied ai|ai software|ai developer)\b", re.I)


def is_energy(company: str, text: str = "", domain_note: str = "") -> bool:
    c = (company or "").lower().strip()
    if c in ENERGY_COMPANIES or any(c.startswith(e + " ") for e in ENERGY_COMPANIES):
        return True
    # domain_note (the AI's own words) is ignored on purpose: notes like "sector differs from energy"
    # made non-energy jobs look like oil & gas ones.
    return len(set(m.group(0).lower() for m in ENERGY_TERMS.finditer(text or ""))) >= 2


def is_ml_heavy(title: str) -> bool:
    return bool(ML_HEAVY_TITLE.search(title or "")) and not LLM_TITLE.search(title or "")


def _visa(job: dict) -> dict:
    """Sponsorship info saved at scan time, or worked out now for older results."""
    extra = job.get("extra") or {}
    if "visa" in job:
        return {"visa": job["visa"], "h1b_history": job.get("h1b_history", 0)}
    if "visa" in extra:
        return {"visa": extra["visa"], "h1b_history": extra.get("h1b_history", 0)}
    return visa_info(job.get("company", ""), job.get("description", ""))


def tags_for(job: dict) -> list[str]:
    title, text = job.get("title", ""), f"{job.get('title', '')} {job.get('description', '')}"
    tags = [visa_label(_visa(job))]
    if is_houston(job.get("location", "")):
        tags.append("Houston")
    if is_energy(job.get("company", ""), text):
        tags.append("Oil & Gas / Energy")
    if AI_LLM.search(title) or (AI_LLM.search(text) and not is_ml_heavy(title)):
        tags.append("AI / LLM")
    if DATA_ENG.search(text):
        tags.append("Data Eng")
    if is_ml_heavy(title):
        tags.append("ML-heavy")
    if (job.get("extra") or {}).get("startup") or job.get("source") == "hacker news":
        tags.append("Startup")
    return tags


def priority_score(job: dict, score: int) -> int:
    """The AI's fit score, adjusted for your preferences. Used to order the list you apply from."""
    tags = tags_for(job)
    bonus = (15 if "Houston" in tags else 0) + (10 if "Oil & Gas / Energy" in tags else 0) \
        + (6 if "AI / LLM" in tags else 0) + (4 if "Data Eng" in tags else 0) - (12 if "ML-heavy" in tags else 0) \
        + (8 if "Sponsors visa" in tags else 5 if "Sponsored H-1B before" in tags else 0) \
        - (40 if "No sponsorship" in tags else 0) + (3 if "Startup" in tags else 0)
    return score + bonus


def scan_order(job: dict, skills_overlap: int) -> tuple:
    """Which not-yet-scored jobs the hourly scan should score first."""
    tags = tags_for(job)
    return ("No sponsorship" not in tags, "Houston" in tags,
            ("Sponsors visa" in tags) * 2 + ("Sponsored H-1B before" in tags), "Oil & Gas / Energy" in tags,
            ("AI / LLM" in tags) + ("Data Eng" in tags) - ("ML-heavy" in tags), skills_overlap)
