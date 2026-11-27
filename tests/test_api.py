"""The website API, the hourly agent and the MongoDB store, using an in-memory fake MongoDB (mongomock)
and fake job boards / AI: no network, no keys, no real database."""
import io
import json
import zlib
from types import SimpleNamespace

import mongomock
import pytest
from docx import Document
from starlette.testclient import TestClient

import agent
import api.index as web
import import_local
from jobhelper import compress
from jobhelper.models import Job, JobScore, ResumeProfile
from jobhelper.store import Store, fingerprint

PASSWORD = "correct horse battery staple"
RESUME_A = b"Ana Lopez\nAI engineer. Python, LLM, RAG, agents."
RESUME_B = b"Ana Lopez\nData engineer. Spark, SQL, Databricks."


def profile(name="Ana", kw="ai engineer"):
    return ResumeProfile(name=name, headline=f"{kw} headline", years_experience=4, seniority="mid",
                         skills=["python", "spark"], target_titles=[kw], search_keywords=[kw], summary="s",
                         strengths=["x"])


def job(i, **kw):
    base = dict(id=f"greenhouse:acme:{i}", title=f"Data Engineer {i}", company="Acme", location="Houston, TX",
                url=f"https://x/{i}", apply_url=f"https://x/{i}/apply", source="greenhouse",
                description="python spark sql " * 5, extra={"visa": "unknown", "h1b_history": 3})
    base.update(kw)
    return Job(**base)


def _bulk_write(self, ops, ordered=True):
    """mongomock can't read pymongo 4.19's bulk operations, so apply them one by one (tests only)."""
    upserted = 0
    for op in ops:
        r = self.update_one(op._filter, op._doc, upsert=op._upsert)
        upserted += 1 if r.upserted_id is not None else 0
    return SimpleNamespace(upserted_count=upserted)


async def _noop():
    return None


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(mongomock.collection.Collection, "bulk_write", _bulk_write)
    s = Store("", client=mongomock.MongoClient())
    monkeypatch.setattr(web, "_store", s)
    monkeypatch.setenv("MONGODB_URI", "mongodb://fake")
    return s


@pytest.fixture
def fake_ai(monkeypatch):
    calls = {"analyze": 0, "score": []}

    def analyze(llm, text, focus):
        calls["analyze"] += 1
        return profile(kw="ai engineer" if "AI" in text else "data engineer")

    def score(llm, text, prof, jobs, progress=None, focus=""):
        calls["score"].append((fingerprint(text), [j.id for j in jobs]))
        base = 85 if "AI" in text else 65
        return {j.id: JobScore(job_id=j.id, score=base, verdict="Strong match", why=["fits"], gaps=[],
                               resume_tip="tip") for j in jobs}
    monkeypatch.setattr(agent.ai, "analyze_resume", analyze)
    monkeypatch.setattr(agent.ai, "score_jobs", score)
    monkeypatch.setattr(web.ai, "cover_letter", lambda llm, text, prof, j: f"Dear {j.company}")
    return calls


@pytest.fixture
def client(monkeypatch, store, fake_ai):
    monkeypatch.setenv("APP_PASSWORD", PASSWORD)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setattr(web, "_llm", None)
    monkeypatch.setattr(web.asyncio, "sleep", lambda s: _noop())
    c = TestClient(web.app, base_url="https://testserver")  # the session cookie is HTTPS-only
    return c


def login(c):
    assert c.post("/api/login", json={"password": PASSWORD}).status_code == 200


def llm():
    return agent.ai.LLM(base_url="https://fake", api_key="k", model="m")


def upload_masters(c):
    assert c.post("/api/masters?slot=1&name=ai.txt&label=AI%20resume", content=RESUME_A).status_code == 200
    assert c.post("/api/masters?slot=2&name=data.txt&label=Data%20resume", content=RESUME_B).status_code == 200


# ---- password ------------------------------------------------------------------------------


def test_fails_closed_without_password(client, monkeypatch):
    monkeypatch.delenv("APP_PASSWORD")
    assert "APP_PASSWORD" in client.get("/api/status").json()["password_problem"]
    assert client.post("/api/login", json={"password": ""}).status_code == 503
    assert client.get("/api/data").status_code == 503


def test_short_password_refused(client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "short")
    assert client.post("/api/login", json={"password": "short"}).status_code == 503


def test_endpoints_need_login(client):
    for path in ("/api/jobs/status", "/api/masters", "/api/masters/label", "/api/masters/delete",
                 "/api/cover-letter", "/api/applications", "/api/applications/resume",
                 "/api/applications/resume/delete", "/api/search-settings"):
        assert client.post(path, json={}).status_code == 401, path
    for path in ("/api/data", "/api/jobs", "/api/search-settings", "/api/notifications",
                 "/api/masters/file", "/api/applications/resume", "/api/cover-letter"):
        assert client.get(path).status_code == 401, path


def test_wrong_password_forged_cookie_and_password_change(client, monkeypatch):
    assert client.post("/api/login", json={"password": "nope"}).status_code == 401
    client.cookies.set(web.COOKIE, "9999999999.deadbeef")
    assert client.get("/api/data").status_code == 401
    r = client.post("/api/login", json={"password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    assert client.get("/api/data").status_code == 200
    monkeypatch.setenv("APP_PASSWORD", PASSWORD + "-changed")  # changing the password signs everyone out
    assert client.get("/api/data").status_code == 401


def test_missing_database_setting(client, monkeypatch):
    login(client)
    monkeypatch.delenv("MONGODB_URI")
    monkeypatch.setattr(web, "_store", None)
    assert "MONGODB_URI" in client.get("/api/status").json()["db_problem"]
    assert client.get("/api/data").status_code == 503


def test_search_location_preferences(client, store):
    login(client)
    assert client.get("/api/search-settings").json() == {"locations": [], "scheduled_time": "08:00"}
    out = client.post("/api/search-settings", json={
        "locations": [" Austin, TX ", "austin, tx", "London, UK"], "scheduled_time": "12:00"
    })
    assert out.status_code == 200
    assert out.json()["locations"] == ["Austin, TX", "London, UK"]
    assert out.json()["scheduled_time"] == "12:00"
    settings = client.get("/api/data").json()["search_settings"]
    assert settings == {"locations": ["Austin, TX", "London, UK"], "scheduled_time": "12:00"}
    assert client.post("/api/search-settings", json={"locations": "Austin"}).status_code == 400
    assert client.post("/api/search-settings", json={"locations": [], "scheduled_time": "12:30"}).status_code == 400


def test_scheduled_run_can_be_claimed_once_per_day(store):
    assert store.claim_scheduled_run("2026-11-20")
    assert not store.claim_scheduled_run("2026-11-20")
    assert store.release_scheduled_run("2026-11-20")
    assert store.claim_scheduled_run("2026-11-20")
    assert not store.release_scheduled_run("2026-11-19")
    assert store.claim_scheduled_run("2026-11-21")
    assert store.search_settings()["scheduled_time"] == "08:00"


def test_jobs_filter_by_posted_date(client, store):
    login(client)
    store.db.jobs.insert_many([
        {"_id": "j:austin", "status": "new", "visa": "unknown", "location": "Austin, TX",
         "posted": "2026-11-20", "best": {"score": 80}, "first_seen_at": store.last_searched()},
        {"_id": "j:london", "status": "new", "visa": "unknown", "location": "London, UK",
         "posted": "2026-11-15", "best": {"score": 75}},
        {"_id": "j:unknown", "status": "new", "visa": "unknown", "location": "Austin, TX",
         "best": {"score": 90}},
    ])
    out = client.get("/api/jobs?state=new&min=0&posted_after=2026-11-10&posted_before=2026-11-30").json()
    assert out["total"] == 1 and out["jobs"][0]["id"] == "j:austin"
    assert client.get("/api/jobs?posted_after=not-a-date").status_code == 400
    assert client.get("/api/jobs?posted_after=2026-11-30&posted_before=2026-11-10").status_code == 400


# ---- compression ---------------------------------------------------------------------------


def test_shrink_is_lossless_for_text_and_docx():
    text = b"Experienced engineer. " * 400
    packed = compress.shrink("cv.txt", text)
    assert packed["encoding"] == "zlib" and packed["stored_size"] < len(text) / 5
    assert compress.restore(packed["stored"], packed["encoding"]) == text

    doc = Document()
    for _ in range(50):
        doc.add_paragraph("Built data pipelines with Spark and Databricks.")
    buf = io.BytesIO()
    doc.save(buf)
    packed = compress.shrink("cv.docx", buf.getvalue())
    restored = compress.restore(packed["stored"], packed["encoding"])
    assert packed["stored_size"] <= len(buf.getvalue())
    assert Document(io.BytesIO(restored)).paragraphs[0].text == "Built data pipelines with Spark and Databricks."


def test_shrink_keeps_unreadable_pdf_as_is():
    packed = compress.shrink("broken.pdf", b"%PDF-1.4 not really a pdf")
    assert compress.restore(packed["stored"], packed["encoding"]) == b"%PDF-1.4 not really a pdf"


# ---- the hourly agent ----------------------------------------------------------------------


def test_agent_without_masters_records_a_note(store, fake_ai):
    s = agent.run(store, llm())
    assert s["found"] == 0 and "No master resumes" in s["errors"][0]
    assert store.last_run()["errors"]


def test_agent_scores_each_job_against_both_resumes(client, store, fake_ai, monkeypatch):
    login(client)
    upload_masters(client)
    jobs = [job(1), job(2), job(3, company="Shell", location="Remote - United States",
                              extra={"visa": "no", "h1b_history": 0})]
    monkeypatch.setattr(agent, "search_all", lambda kw, remote, locations=None: jobs)

    s = agent.run(store, llm(), per_resume=10)
    assert s["found"] == 3 and s["new_jobs"] == 3 and s["scored"] == {"1": 3, "2": 3}
    assert fake_ai["analyze"] == 2  # each resume read once
    doc = store.job("greenhouse:acme:1")
    assert len(doc["scores"]) == 2 and doc["best"] == {"score": 85, "slot": "1", "hash": fingerprint(RESUME_A.decode())}
    assert doc["priority"] == 85 and doc["status"] == "new"
    assert len(store.job("greenhouse:acme:3")["scores"]) == 2  # sponsorship no longer affects eligibility
    assert all(
        store.job(f"greenhouse:acme:{i}")["priority"] == store.job(f"greenhouse:acme:{i}")["best"]["score"]
        for i in (1, 2, 3)
    )
    store.db.jobs.update_one({"_id": "greenhouse:acme:2"}, {"$set": {"best.score": 65}})
    alerts = client.get("/api/notifications").json()
    assert alerts["total"] == 2 and alerts["jobs"][0]["best"]["score"] == 85

    # A second run doesn't score or read the resumes again.
    s = agent.run(store, llm())
    assert s["new_jobs"] == 0 and s["scored"] == {"1": 0, "2": 0} and fake_ai["analyze"] == 2

    # The website lists all three U.S. postings using resume-fit scores, without category or visa filters.
    out = client.get("/api/jobs?state=new&min=0").json()
    assert out["total"] == 3
    j = out["jobs"][0]
    assert [r["label"] for r in j["by_resume"]] == ["AI resume", "Data resume"] and j["best"]["score"] == 85
    assert "description" not in j and j["closed"] is False
    assert j["is_new"] is False  # found in the first run, not the latest one
    assert client.get("/api/jobs?state=new&min=90").json()["total"] == 0
    assert client.get("/api/jobs?state=new&q=engineer%202").json()["total"] == 1
    assert client.get("/api/jobs?state=new&startups=1&houston=1&energy=1&sponsors=1").json()["total"] == 3
    assert client.get("/api/notifications").json()["total"] == 0
    counts = client.get("/api/data").json()["counts"]
    assert counts["new"] == 3 and counts["unscored"] == 0


def test_agent_uses_saved_locations_for_search_and_results(client, store, fake_ai, monkeypatch):
    login(client)
    upload_masters(client)
    store.save_search_settings(["Austin, TX"])
    captured = {}
    austin_job = job(1, location="Austin, TX")

    def fake_search(keywords, include_remote, locations=None):
        captured["keywords"] = keywords
        captured["locations"] = locations
        return [austin_job]

    monkeypatch.setattr(agent, "search_all", fake_search)
    agent.run(store, llm())
    assert captured["keywords"] == ["ai engineer", "data engineer"]
    assert captured["locations"] == ["Austin, TX"]
    assert client.get("/api/jobs?state=new&min=0").json()["total"] == 1


def test_filled_jobs_are_marked_closed(client, store, fake_ai, monkeypatch):
    login(client)
    upload_masters(client)
    monkeypatch.setattr(agent, "search_all", lambda kw, remote, locations=None: [job(1), job(2)])
    agent.run(store, llm())
    monkeypatch.setattr(agent, "search_all", lambda kw, remote, locations=None: [job(1)])  # job 2 was filled
    agent.run(store, llm())
    jobs = {j["id"]: j for j in client.get("/api/jobs?state=new").json()["jobs"]}
    assert jobs["greenhouse:acme:2"]["closed"] is True and jobs["greenhouse:acme:1"]["closed"] is False
    assert client.get("/api/jobs?state=new&hide_closed=1").json()["total"] == 1


def test_replacing_a_resume_rescores_and_reranks(client, store, fake_ai, monkeypatch):
    login(client)
    upload_masters(client)
    monkeypatch.setattr(agent, "search_all", lambda kw, remote, locations=None: [job(1)])
    agent.run(store, llm())
    assert store.job("greenhouse:acme:1")["best"]["slot"] == "1"
    client.post("/api/masters/delete", json={"slot": "1"})  # the better resume is gone: ranking follows at once
    assert store.job("greenhouse:acme:1")["best"]["slot"] == "2"
    client.post("/api/masters?slot=1&name=new.txt", content=b"Ana\nNew AI resume")
    agent.run(store, llm())
    assert len(store.job("greenhouse:acme:1")["scores"]) == 3  # old score kept apart, new one added


def test_agent_failure_is_saved(store, monkeypatch, fake_ai):
    store.save_master("1", "A", "a.txt", "text/plain", RESUME_A, RESUME_A.decode())
    monkeypatch.setattr(agent.Store, "from_env", classmethod(lambda cls: store))

    def boom(*a, **kwargs):
        raise RuntimeError("boards down")
    monkeypatch.setattr(agent, "search_all", boom)
    monkeypatch.setattr("sys.argv", ["agent.py"])
    monkeypatch.setattr(agent, "make_llm", llm)
    assert agent.main() == 1
    assert store.last_run()["failed"] and "boards down" in store.last_run()["errors"][0]


# ---- website actions -----------------------------------------------------------------------


def test_master_resume_upload_download_rename(client, store):
    login(client)
    r = client.post("/api/masters?slot=1&name=ai.txt&label=AI", content=RESUME_A)
    m = r.json()["master"]
    assert m["label"] == "AI" and m["size"] == len(RESUME_A) and m["analyzed"] is False
    assert client.get("/api/masters/file?slot=1").content == RESUME_A
    client.post("/api/masters/label", json={"slot": "1", "label": "AI engineer"})
    assert client.get("/api/data").json()["masters"][0]["label"] == "AI engineer"
    assert client.post("/api/masters?slot=3&name=a.txt", content=RESUME_A).status_code == 400
    assert client.post("/api/masters?slot=1&name=a.exe", content=b"x").status_code == 400


def test_apply_with_resume_discard_and_restore(client, store, fake_ai, monkeypatch):
    login(client)
    upload_masters(client)
    monkeypatch.setattr(agent, "search_all", lambda kw, remote, locations=None: [job(1), job(2)])
    agent.run(store, llm())

    # Applied, with the resume used (compressed in the database, original on download).
    assert client.post("/api/applications/resume?job_id=greenhouse:acme:1&name=cv.txt", content=b"x").status_code == 404
    client.post("/api/jobs/status", json={"job_id": "greenhouse:acme:1", "status": "applied"})
    sent = b"Tailored resume for Acme. " * 200
    info = client.post("/api/applications/resume?job_id=greenhouse:acme:1&name=acme.txt", content=sent).json()["resume"]
    assert info["original_size"] == len(sent) and info["stored_size"] < len(sent) / 5
    stored = store.db.application_resumes.find_one({"_id": "greenhouse:acme:1"})
    assert zlib.decompress(stored["data"]) == sent
    assert client.get("/api/applications/resume?job_id=greenhouse:acme:1").content == sent
    apps = client.get("/api/data").json()["applications"]
    assert apps["greenhouse:acme:1"]["resume"]["name"] == "acme.txt" and apps["greenhouse:acme:1"]["fit"] == 85
    client.post("/api/applications", json={"action": "status", "job_id": "greenhouse:acme:1", "status": "Interview"})

    # Discarded jobs leave the list, and the agent doesn't bring them back.
    client.post("/api/jobs/status", json={"job_id": "greenhouse:acme:2", "status": "discarded"})
    agent.run(store, llm())
    assert client.get("/api/jobs?state=new").json()["total"] == 0
    assert client.get("/api/jobs?state=discarded").json()["total"] == 1
    assert client.get("/api/jobs?state=applied").json()["total"] == 1
    assert store.job("greenhouse:acme:1")["status"] == "applied"

    client.post("/api/jobs/status", json={"job_id": "greenhouse:acme:2", "status": "new"})
    assert client.get("/api/jobs?state=new").json()["total"] == 1

    # Removing the application puts the job back and deletes its resume.
    client.post("/api/applications", json={"action": "remove", "job_id": "greenhouse:acme:1"})
    assert store.job("greenhouse:acme:1")["status"] == "new"
    assert store.db.application_resumes.count_documents({}) == 0


def test_cover_letter_saved_per_resume(client, store, fake_ai, monkeypatch):
    login(client)
    upload_masters(client)
    monkeypatch.setattr(agent, "search_all", lambda kw, remote, locations=None: [job(1)])
    r = client.post("/api/cover-letter", json={"job_id": "greenhouse:acme:1", "slot": "1"})
    assert r.status_code == 400 and "hasn't been read" in r.json()["error"]  # agent hasn't read the resume yet
    agent.run(store, llm())
    assert client.post("/api/cover-letter", json={"job_id": "greenhouse:acme:1", "slot": "1"}).json()["letter"] == "Dear Acme"
    assert client.get("/api/cover-letter?job_id=greenhouse:acme:1&slot=1").json()["letter"] == "Dear Acme"
    assert client.get("/api/cover-letter?job_id=greenhouse:acme:1&slot=2").json()["letter"] is None


def test_import_applications_endpoint(client):
    login(client)
    r = client.post("/api/applications", json={"action": "import", "applications": {
        "a": {"title": "T", "company": "C", "status": "Offer", "applied_on": "2026-11-01"},
        "b": {"company": "no title, skipped"}}}).json()
    assert r["imported"] == 1 and r["applications"]["a"]["status"] == "Offer"
    assert client.post("/api/applications", json={"action": "status", "job_id": "zz", "status": "Offer"}).status_code == 404


# ---- one-time import of the desktop version's files ----------------------------------------


def test_import_local_history_links_scores_to_resume(store, tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "resume.pdf").write_bytes(b"unused")
    monkeypatch.setattr(import_local, "DATA", data)
    monkeypatch.setattr(import_local, "extract_text", lambda name, b: RESUME_A.decode())
    monkeypatch.setattr(import_local.Store, "from_env", classmethod(lambda cls: store))
    rec = {**job(7).to_dict(), "score": 77, "verdict": "Good match", "why": ["w"], "gaps": [], "resume_tip": "t",
           "scanned_at": "2026-11-09T10:00", "last_seen_open": "2026-11-10T09:00", "visa": "unknown", "h1b_history": 2}
    (data / "scan_history.json").write_text(json.dumps([rec, {**rec, "id": "x:y:8", "visa": "no"}]))
    (data / "applications.json").write_text(json.dumps({rec["id"]: {"title": rec["title"], "company": "Acme"}}))

    assert import_local.main() == 0
    assert import_local.main() == 0  # running again changes nothing
    assert store.db.jobs.count_documents({}) == 2
    doc = store.job(rec["id"])
    assert doc["scores"][fingerprint(RESUME_A.decode())]["score"] == 77 and doc["status"] == "applied"
    assert doc.get("best") is None  # no master resumes yet
    store.save_master("1", "A", "a.pdf", "application/pdf", b"pdf", RESUME_A.decode())  # same resume uploaded
    store.rerank()
    assert store.job(rec["id"])["best"]["score"] == 77
