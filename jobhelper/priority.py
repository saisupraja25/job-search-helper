"""Resume-fit scoring prompts and descriptive job tags shared across the app."""
from __future__ import annotations

import re

from .filters import is_houston
from .visa import visa_info, visa_label

FOCUS = (
    "Evaluate each job only against evidence in the candidate's resume: relevant skills, experience, "
    "seniority, responsibilities, and demonstrated accomplishments. Do not award preference points based on "
    "the job's city, employer's industry, company size, or visa sponsorship. Credit domain-specific qualifications "
    "only when the posting requires them and the resume shows them. Treat missing qualifications as gaps only "
    "when the posting requires them."
)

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


def priority_score(score: int) -> int:
    """Keep ranking equal to the AI's resume-fit score."""
    return score


def scan_order(skills_overlap: int) -> tuple[int]:
    """Prioritize jobs with more overlap between the resume's skills and posting text."""
    return (skills_overlap,)
