"""The Vercel web API: password protection, MongoDB storage and the request flow.
Uses an in-memory fake MongoDB (mongomock) and fake AI/search functions: no network, no keys."""
import mongomock
import pytest
from starlette.testclient import TestClient

import api.index as web
from jobhelper.models import Job, JobScore, ResumeProfile
from jobhelper.store import Store

PASSWORD = "correct horse battery staple"
PROFILE = {"name": "Ana", "headline": "Data engineer", "years_experience": 4, "seniority": "mid",
           "skills": ["python", "spark"], "target_titles": ["data engineer"], "search_keywords": ["data engineer"],
           "summary": "s", "strengths": ["x"]}
JOB = {"id": "greenhouse:acme:1", "title": "Data Engineer", "company": "Acme", "location": "Houston, TX",
       "url": "https://x", "apply_url": "https://x/apply", "source": "greenhouse", "remote": False,
       "description": "python spark", "posted": ""}


async def _noop():
    return None


def _bulk_write(self, ops, ordered=True):
    """mongomock can't read pymongo 4.19's bulk operations, so apply them one by one (tests only)."""
    for op in ops:
        self.update_one(op._filter, op._doc, upsert=op._upsert)


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(mongomock.collection.Collection, "bulk_write", _bulk_write)
    s = Store("", client=mongomock.MongoClient())
    monkeypatch.setattr(web, "_store", s)
    monkeypatch.setenv("MONGODB_URI", "mongodb://fake")
    return s


@pytest.fixture
def client(monkeypatch, store):
    monkeypatch.setenv("APP_PASSWORD", PASSWORD)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setattr(web, "_llm", None)
    monkeypatch.setattr(web.asyncio, "sleep", lambda s: _noop())
    monkeypatch.setattr(web.ai, "analyze_resume", lambda llm, text, roles: ResumeProfile(**PROFILE))

    def fake_part(keywords, include_remote, part, parts):
        if part:
            return []
        return [Job(**JOB, extra={"visa": "unknown", "h1b_history": 3}),
                Job(**{**JOB, "id": "greenhouse:acme:2"}, extra={"visa": "no", "h1b_history": 0})]
    monkeypatch.setattr(web, "search_part", fake_part)

    def fake_score(llm, resume_text, profile, jobs):
        assert resume_text == "Ana\nPython, Spark" and profile.name == "Ana"  # read back from the database
        return {j.id: JobScore(job_id=j.id, score=81, verdict="Strong match", why=["a"], gaps=[], resume_tip="t")
                for j in jobs}
    monkeypatch.setattr(web.ai, "score_jobs", fake_score)
    monkeypatch.setattr(web.ai, "cover_letter", lambda llm, text, profile, job: f"Dear {job.company}")
    return TestClient(web.app, base_url="https://testserver")  # the session cookie is HTTPS-only


def login(c):
    assert c.post("/api/login", json={"password": PASSWORD}).status_code == 200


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
    for path in ("/api/resume", "/api/resume/forget", "/api/analyze", "/api/search", "/api/searches",
                 "/api/score", "/api/cover-letter", "/api/applications"):
        assert client.post(path, json={}).status_code == 401, path
    for path in ("/api/data", "/api/resume/file"):
        assert client.get(path).status_code == 401, path
    assert client.get("/api/status").json() == {"password_problem": None, "logged_in": False}


def test_wrong_password_and_forged_cookie(client):
    assert client.post("/api/login", json={"password": "nope"}).status_code == 401
    client.cookies.set(web.COOKIE, "9999999999.deadbeef")
    assert client.get("/api/data").status_code == 401


def test_login_cookie_and_logout(client, monkeypatch):
    r = client.post("/api/login", json={"password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    status = client.get("/api/status").json()
    assert status["logged_in"] and status["db_problem"] is None
    monkeypatch.setenv("APP_PASSWORD", PASSWORD + "-changed")  # changing the password signs everyone out
    assert client.get("/api/status").json()["logged_in"] is False


def test_missing_database_setting(client, monkeypatch):
    login(client)
    monkeypatch.delenv("MONGODB_URI")
    monkeypatch.setattr(web, "_store", None)
    assert "MONGODB_URI" in client.get("/api/status").json()["db_problem"]
    r = client.get("/api/data")
    assert r.status_code == 503 and "MONGODB_URI" in r.json()["error"]


# ---- the full flow, saved in the database --------------------------------------------------


def test_full_flow_is_saved(client, store):
    login(client)
    assert client.get("/api/data").json()["resume"] is None

    # 1. Resume: file and text saved; the original file can be downloaded again.
    assert client.post("/api/resume?name=cv.txt", content=b"Ana\nPython, Spark").status_code == 200
    saved = store.resume_file()
    assert bytes(saved["data"]) == b"Ana\nPython, Spark" and saved["text"] == "Ana\nPython, Spark"
    r = client.get("/api/resume/file")
    assert r.content == b"Ana\nPython, Spark" and "cv.txt" in r.headers["content-disposition"]

    # 2. Analyze: profile saved.
    assert client.post("/api/analyze", json={"roles": "Data Engineer"}).json()["profile"]["name"] == "Ana"
    assert store.profile()["profile"]["name"] == "Ana"

    # 3. Search: every job found is saved, except ones that rule out sponsorship.
    jobs = client.post("/api/search", json={"part": 0, "keywords": ["data engineer"]}).json()["jobs"]
    assert [j["id"] for j in jobs] == [JOB["id"]] and jobs[0]["dlen"] == len(JOB["description"])
    doc = store.db.jobs.find_one({"_id": JOB["id"]})
    assert "Houston" in doc["tags"] and doc["visa_label"] == "Sponsored H-1B before" and doc["first_seen_at"]
    assert store.db.jobs.count_documents({}) == 1

    # 4. Remember the search, score it, write a letter: all saved.
    client.post("/api/searches", json={"job_ids": [JOB["id"]], "keywords": ["data engineer"], "total_found": 1})
    assert client.post("/api/score", json={"job_ids": [JOB["id"]]}).json()["scores"][JOB["id"]]["score"] == 81
    assert client.post("/api/cover-letter", json={"job_id": JOB["id"]}).json()["letter"] == "Dear Acme"

    # 5. Applications.
    client.post("/api/applications", json={"action": "mark", "job_id": JOB["id"]})
    apps = client.post("/api/applications", json={"action": "status", "job_id": JOB["id"], "status": "Interview"})
    assert apps.json()["applications"][JOB["id"]]["status"] == "Interview"

    # Signing in from another device shows the same data.
    other = TestClient(web.app, base_url="https://testserver")
    login(other)
    data = other.get("/api/data").json()
    assert data["resume"]["name"] == "cv.txt" and data["profile"]["name"] == "Ana"
    assert data["scores"][JOB["id"]]["score"] == 81 and data["letters"][JOB["id"]] == "Dear Acme"
    assert data["applications"][JOB["id"]]["title"] == "Data Engineer"
    assert data["last_search"]["total_found"] == 1 and data["saved_jobs"] == 1

    # Deleting the resume keeps applications and saved jobs.
    client.post("/api/resume/forget")
    data = client.get("/api/data").json()
    assert data["resume"] is None and data["profile"] is None and data["applications"]
    assert store.db.jobs.count_documents({}) == 1


def test_new_search_keeps_score_and_first_seen(client, store):
    login(client)
    client.post("/api/search", json={"part": 0})
    store.save_scores({JOB["id"]: {"job_id": JOB["id"], "score": 70}})
    first = store.db.jobs.find_one({"_id": JOB["id"]})["first_seen_at"]
    client.post("/api/search", json={"part": 0})
    doc = store.db.jobs.find_one({"_id": JOB["id"]})
    assert doc["ai"]["score"] == 70 and doc["first_seen_at"] == first


def test_score_needs_resume_and_profile(client):
    login(client)
    client.post("/api/search", json={"part": 0})
    r = client.post("/api/score", json={"job_ids": [JOB["id"]]})
    assert r.status_code == 400 and "resume" in r.json()["error"]
    assert client.post("/api/score", json={"job_ids": [JOB["id"]] * 7}).status_code == 400


def test_upload_rules(client):
    login(client)
    assert client.post("/api/resume?name=cv.exe", content=b"x").status_code == 400
    assert client.post("/api/resume?name=cv.txt", content=b"x" * (web.MAX_UPLOAD + 1)).status_code == 400
    assert client.get("/api/resume/file").status_code == 404


def test_import_applications(client):
    login(client)
    r = client.post("/api/applications", json={"action": "import", "applications": {
        "a": {"title": "T", "company": "C", "status": "Offer", "applied_on": "2026-11-01"},
        "b": {"company": "no title, skipped"}}}).json()
    assert r["imported"] == 1 and r["applications"]["a"]["status"] == "Offer"
    assert client.post("/api/applications", json={"action": "status", "job_id": "zz", "status": "Offer"}).status_code == 404
    assert client.post("/api/applications", json={"action": "nope"}).status_code == 400


def test_ai_error_is_reported(client, monkeypatch, store):
    login(client)
    client.post("/api/resume?name=cv.txt", content=b"Ana\nPython, Spark")
    client.post("/api/analyze", json={})
    client.post("/api/search", json={"part": 0})

    def broken(*a):
        raise web.ai.AIError("The AI provider rejected your API key.")
    monkeypatch.setattr(web.ai, "score_jobs", broken)
    r = client.post("/api/score", json={"job_ids": [JOB["id"]]})
    assert r.status_code == 502 and "API key" in r.json()["error"]
