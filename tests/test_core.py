"""Tests that need no network and no API key: HTTP is faked."""
import io

import pytest
from docx import Document

from jobhelper import sources
from jobhelper.models import Job
from jobhelper.resume import ResumeError, extract_text
from jobhelper.tracker import Tracker

# ---- resume reading ------------------------------------------------------------------------

def test_docx_text_including_tables():
    doc = Document()
    doc.add_paragraph("Jane Doe, Data Engineer")
    t = doc.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Skills", "Python, Spark"
    buf = io.BytesIO()
    doc.save(buf)
    text = extract_text("cv.docx", buf.getvalue())
    assert "Jane Doe" in text and "Python, Spark" in text


def test_bad_file_types():
    with pytest.raises(ResumeError):
        extract_text("cv.doc", b"x")
    with pytest.raises(ResumeError):
        extract_text("cv.pdf", b"not a pdf")


def _jobs(n):
    return [Job(id=f"t:{i}", title="Data Engineer", company="C", location="Houston, TX", url="u",
                apply_url="a", source="test", description="Python " * 3) for i in range(n)]


# ---- job sources (faked HTTP) --------------------------------------------------------------

def test_greenhouse_defaults_to_all_us_locations_and_fetches_descriptions(monkeypatch):
    def fake_get(url, params=None):
        if url.endswith("/jobs"):
            return {"jobs": [
                {"id": 1, "title": "Data Engineer", "location": {"name": "Houston, TX"}, "absolute_url": "https://x/1",
                 "company_name": "Acme", "first_published": "2026-10-01T00:00:00"},
                {"id": 2, "title": "Data Engineer", "location": {"name": "London"}, "absolute_url": "https://x/2"},
                {"id": 3, "title": "Recruiter", "location": {"name": "Houston, TX"}, "absolute_url": "https://x/3"},
                {"id": 4, "title": "Data Engineer", "location": {"name": "Austin, TX"}, "absolute_url": "https://x/4"},
            ]}
        return {"content": "&lt;p&gt;Use Python&lt;/p&gt;"}

    monkeypatch.setattr(sources, "_get_json", fake_get)
    jobs = sources.fetch_greenhouse("acme", ["data engineer"], include_remote=True)
    assert [j.id for j in jobs] == ["greenhouse:acme:1", "greenhouse:acme:4"]
    assert jobs[0].description == "Use Python" and jobs[0].posted == "2026-10-01"


def test_greenhouse_filters_to_requested_location(monkeypatch):
    def fake_get(url, params=None):
        if url.endswith("/jobs"):
            return {"jobs": [
                {"id": 1, "title": "Data Engineer", "location": {"name": "Austin, TX"}, "absolute_url": "https://x/1"},
                {"id": 2, "title": "Data Engineer", "location": {"name": "London, UK"}, "absolute_url": "https://x/2"},
            ]}
        return {"content": "Python"}

    monkeypatch.setattr(sources, "_get_json", fake_get)
    jobs = sources.fetch_greenhouse("acme", ["data engineer"], True, ["Austin, TX"])
    assert [j.location for j in jobs] == ["Austin, TX"]


def test_search_all_survives_broken_board(monkeypatch):
    monkeypatch.setattr(sources.companies, "GREENHOUSE", ["ok", "boom"])
    monkeypatch.setattr(sources.companies, "LEVER", [])
    monkeypatch.setattr(sources.companies, "ASHBY", [])

    def fake_gh(slug, kw, rem):
        if slug == "boom":
            raise RuntimeError("bad board")
        return _jobs(2) + [Job(id="dup", title="Data Engineer", company="C", location="Houston, TX", url="", apply_url="",
                               source="x", description="")]

    monkeypatch.setattr(sources.companies, "WORKDAY", [])  # keep this test offline
    monkeypatch.setattr(sources, "fetch_hn", lambda kw, rem: [])
    monkeypatch.setattr(sources, "visa_info", lambda c, t: {"visa": "unknown", "h1b_history": 0})
    monkeypatch.setattr(sources, "fetch_greenhouse", fake_gh)
    jobs = sources.search_all(["data engineer"])
    assert len(jobs) == 1  # same company+title deduped, keeping the one with a description
    assert jobs[0].description


def test_dedupe_keeps_same_role_at_different_locations():
    austin, london = _jobs(2)
    austin.location, london.location = "Austin, TX", "London, UK"
    assert len(sources._dedupe([austin, london])) == 2


# ---- tracker -------------------------------------------------------------------------------

def test_tracker_roundtrip(tmp_path):
    t = Tracker(tmp_path / "apps.json")
    job = {"id": "j1", "title": "DE", "company": "C", "location": "Houston", "apply_url": "https://a"}
    t.mark(job)
    assert t.load()["j1"]["status"] == "Applied"
    t.mark(job, "Interview")
    assert t.load()["j1"]["status"] == "Interview"
    t.remove("j1")
    assert t.load() == {}
    with pytest.raises(ValueError):
        t.mark(job, "Bogus")


def test_tracker_recovers_from_corrupt_file(tmp_path):
    p = tmp_path / "apps.json"
    p.write_text("{not json")
    assert Tracker(p).load() == {}
    assert (tmp_path / "apps.corrupt.json").exists()


def test_workday_uses_all_us_location_facets(monkeypatch):
    facets = [{"facetParameter": "locations", "values": [
        {"descriptor": "TX Houston - Tower", "id": "hou1", "count": 50},
        {"descriptor": "Tulsa, OK", "id": "tul", "count": 80},
        {"descriptor": "San Francisco, CA", "id": "ca1", "count": 30},
        {"descriptor": "London, UK", "id": "lon", "count": 20}]}]
    posts = []

    def fake_post(url, body):
        posts.append(body)
        if not body["appliedFacets"]:
            return {"facets": facets, "total": 130}
        return {"total": 2, "jobPostings": [
            {"title": "Data Engineer", "externalPath": "/job/x/Data-Engineer_R1"},
            {"title": "Pipeline Welder", "externalPath": "/job/x/Welder_R2"}]}

    def fake_get(url, params=None):
        assert url.endswith("/job/x/Data-Engineer_R1")
        return {"jobPostingInfo": {"title": "Data Engineer", "location": "TX Houston - Tower", "jobReqId": "R1",
                                   "jobDescription": "&lt;p&gt;Python&lt;/p&gt;", "startDate": "2026-11-01",
                                   "externalUrl": "https://acme.wd5.myworkdayjobs.com/External/job/x/Data-Engineer_R1"}}

    monkeypatch.setattr(sources, "_post_json", fake_post)
    monkeypatch.setattr(sources, "_get_json", fake_get)
    jobs = sources.fetch_workday(("acme", "wd5", "External", "Acme"), ["data engineer"], True)
    assert posts[1]["appliedFacets"] == {"locations": ["hou1", "tul", "ca1"]}
    assert [j.id for j in jobs] == ["workday:acme:R1"]
    assert jobs[0].apply_url.endswith("/apply") and jobs[0].description == "Python"
    assert "Houston" in jobs[0].location


def test_workday_location_facet_matches_requested_city():
    facets = [{"facetParameter": "locations", "values": [
        {"descriptor": "Austin", "id": "aus", "count": 10},
        {"descriptor": "London", "id": "lon", "count": 20},
    ]}]
    assert sources.location_facet(facets, ["Austin, TX"]) == ("locations", ["aus"])
