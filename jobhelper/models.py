"""Shared data types."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from pydantic import BaseModel, Field


@dataclass
class Job:
    """One job posting, normalized across all sources."""

    id: str  # unique across sources, e.g. "greenhouse:samsara:12345"
    title: str
    company: str
    location: str
    url: str  # page describing the job
    apply_url: str  # page where you submit the application
    source: str  # greenhouse | lever | ashby | workday
    remote: bool = False
    description: str = ""
    posted: str = ""  # ISO date when known
    extra: dict = field(default_factory=dict)  # source-specific bits (e.g. greenhouse board/job id)

    def __post_init__(self):
        self.title = " ".join(self.title.split())
        self.company = " ".join(self.company.split())

    def to_dict(self) -> dict:
        return asdict(self)


# ---- Structured outputs returned by Claude -------------------------------------------------


class ResumeProfile(BaseModel):
    """What Claude extracts from the uploaded resume."""

    name: str = Field(description="Candidate's full name, or empty string if not present")
    headline: str = Field(description="One-line professional headline, e.g. 'Data engineer, 4 yrs, Python/Spark/AWS'")
    years_experience: float = Field(description="Total years of professional experience (best estimate from dates)")
    seniority: Literal["entry", "mid", "senior", "staff_or_above"]
    skills: list[str] = Field(description="Technical skills, languages, frameworks and tools found in the resume")
    target_titles: list[str] = Field(description="Job titles this person is a realistic fit for")
    search_keywords: list[str] = Field(
        description="Short job-title phrases (2-4 words, lowercase) to search job boards with, e.g. 'data engineer'"
    )
    summary: str = Field(description="2-3 sentence summary of the candidate's background")
    strengths: list[str] = Field(description="Top 3-5 selling points backed by the resume")


class JobScore(BaseModel):
    job_id: str
    score: int = Field(description="0-100 fit score")
    verdict: Literal["Strong match", "Good match", "Stretch", "Poor match"]
    why: list[str] = Field(description="2-4 short reasons this job fits, citing resume evidence")
    gaps: list[str] = Field(description="Requirements in the posting the resume does not show (empty if none)")
    resume_tip: str = Field(description="One concrete tweak to the resume that would help for this job")
    matched_skills: list[str] = Field(default_factory=list, description="Resume skills the job asks for")
    domain_match: str = Field(default="", description="How the job's domain/industry fits the candidate's")


class ScoreBatch(BaseModel):
    results: list[JobScore]
