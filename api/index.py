"""Web API for the Vercel version of Job Search Helper.

The page in public/ calls these endpoints. Everything except /api/status and /api/login needs the
password set in the APP_PASSWORD environment variable.

Your data is saved in MongoDB (MONGODB_URI), see jobhelper/store.py: the resume file and its text, the
profile the AI read from it, every job a search finds, the AI's scores and cover letters, and your
applications. So it's the same on every device you sign in from.

Long jobs are split into short requests so none hits Vercel's time limit:
  - the job-board search runs as SEARCH_PARTS requests (the page sends them in parallel)
  - the AI scores a few jobs per request (the page sends one batch after another)

Run locally:  vercel dev   (or: uvicorn api.index:app --reload, for the API alone)
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import sys
import time
from functools import wraps
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:  # local runs read .env; on Vercel the settings come from the project's Environment Variables
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from pymongo.errors import PyMongoError  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.concurrency import run_in_threadpool  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import JSONResponse, Response  # noqa: E402
from starlette.routing import Route  # noqa: E402

from jobhelper import llm as ai  # noqa: E402
from jobhelper.filters import DEFAULT_KEYWORDS, keyword_overlap, normalize_keywords  # noqa: E402
from jobhelper.models import Job, ResumeProfile  # noqa: E402
from jobhelper.priority import scan_order, tags_for  # noqa: E402
from jobhelper.resume import ResumeError, extract_text  # noqa: E402
from jobhelper.sources import search_part  # noqa: E402
from jobhelper.store import STATUSES, Store, StoreNotConfigured  # noqa: E402
from jobhelper.visa import visa_label  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("api")

COOKIE = "jsh_session"
SESSION_SECONDS = 7 * 24 * 3600
MIN_PASSWORD = 12
MAX_UPLOAD = 4 * 1024 * 1024  # Vercel refuses request bodies over 4.5 MB
MAX_JSON = 1024 * 1024
SEARCH_PARTS = 6
MAX_JOBS_PER_SCORE = 6
MAX_JOBS_PER_SEARCH = 60
MAX_KEYWORDS = 20
JOB_FIELDS = ("id", "title", "company", "location", "url", "apply_url", "source", "remote", "description", "posted")
DB_DOWN = ("Could not reach the database. In MongoDB Atlas, check that Network Access allows connections from "
           "anywhere (0.0.0.0/0), since Vercel's addresses change, and that MONGODB_URI is correct.")


class BadRequest(ValueError):
    pass


class NotFound(LookupError):
    pass


# ---- Password and session cookie -----------------------------------------------------------


def _password() -> str:
    return os.getenv("APP_PASSWORD", "")


def _password_problem() -> str | None:
    if not _password():
        return "APP_PASSWORD is not set. Add it in Vercel: Project Settings > Environment Variables."
    if len(_password()) < MIN_PASSWORD:
        return f"APP_PASSWORD must be at least {MIN_PASSWORD} characters."
    return None


def _signing_key() -> bytes:
    # Changing APP_PASSWORD (or SESSION_SECRET) signs everyone out.
    material = "jsh-session\0" + _password() + "\0" + os.getenv("SESSION_SECRET", "")
    return hashlib.sha256(material.encode()).digest()


def _sign(expires: int) -> str:
    return hmac.new(_signing_key(), str(expires).encode(), hashlib.sha256).hexdigest()


def _new_token() -> str:
    expires = int(time.time()) + SESSION_SECONDS
    return f"{expires}.{_sign(expires)}"


def _logged_in(request: Request) -> bool:
    if _password_problem():
        return False
    expires, _, sig = (request.cookies.get(COOKIE) or "").partition(".")
    if not expires.isdigit() or int(expires) < time.time():
        return False
    return hmac.compare_digest(sig, _sign(int(expires)))


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def protected(handler):
    """Require the password, and turn errors into friendly JSON messages."""

    @wraps(handler)
    async def wrapper(request: Request):
        problem = _password_problem()
        if problem:
            return _error(problem, 503)
        if not _logged_in(request):
            return _error("Please sign in again.", 401)
        try:
            return await handler(request)
        except (BadRequest, ResumeError) as e:
            return _error(str(e), 400)
        except NotFound as e:
            return _error(str(e), 404)
        except ai.AIError as e:
            return _error(str(e), 502)
        except StoreNotConfigured as e:
            return _error(str(e), 503)
        except PyMongoError:
            log.exception("Database error in %s", request.url.path)
            return _error(DB_DOWN, 503)
        except Exception:
            log.exception("Unexpected error in %s", request.url.path)
            return _error("Something went wrong on the server. Please try again.", 500)

    return wrapper


async def _json(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_JSON:
        raise BadRequest("Request is too large.")
    try:
        data = json.loads(body or b"{}")
    except json.JSONDecodeError as e:
        raise BadRequest("Request was not valid JSON.") from e
    if not isinstance(data, dict):
        raise BadRequest("Request was not a JSON object.")
    return data


def _ids(data: dict, key: str, limit: int) -> list[str]:
    raw = data.get(key)
    if not isinstance(raw, list) or not raw or len(raw) > limit:
        raise BadRequest(f"Send between 1 and {limit} job ids.")
    return [str(x)[:300] for x in raw]


def _job_id(data: dict) -> str:
    jid = data.get("job_id")
    if not isinstance(jid, str) or not jid:
        raise BadRequest("Missing job id.")
    return jid[:300]


# ---- Shared connections (one per server instance, reused across requests) -----------------

_llm: ai.LLM | None = None
_store: Store | None = None


def get_llm() -> ai.LLM:
    global _llm
    if _llm is None:
        _llm = ai.LLM(
            base_url=os.getenv("LLM_BASE_URL", ai.PRESETS["groq"][0]).strip(),
            api_key=os.getenv("LLM_API_KEY", "").strip(),
            model=os.getenv("LLM_MODEL", ai.PRESETS["groq"][1]).strip(),
            batch_size=max(1, min(MAX_JOBS_PER_SCORE, int(os.getenv("LLM_BATCH_SIZE", "3") or 3))),
        )
    return _llm


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store.from_env()
    _store.ensure_indexes()
    return _store


def _ready_llm() -> ai.LLM:
    llm = get_llm()
    problem = llm.configured
    if problem:
        raise BadRequest(f"AI not set up: {problem.replace(' in .env', '')}. Add it in Vercel's Environment Variables.")
    return llm


def _resume_and_profile(store: Store, need_profile: bool = True) -> tuple[str, ResumeProfile | None]:
    resume = store.resume()
    if not resume or not resume.get("text"):
        raise BadRequest("Please upload your resume first.")
    if not need_profile:
        return resume["text"][:ai.MAX_RESUME_CHARS], None
    prof = store.profile()
    if not prof:
        raise BadRequest("Please analyze your resume first.")
    return resume["text"][:ai.MAX_RESUME_CHARS], ResumeProfile.model_validate(prof["profile"])


def _job(raw: dict) -> Job:
    return Job(**{k: (bool(raw.get(k)) if k == "remote" else str(raw.get(k) or "")) for k in JOB_FIELDS},
               extra=raw.get("extra") or {})


# ---- Endpoints -----------------------------------------------------------------------------


async def status(request: Request):
    problem = _password_problem()
    out = {"password_problem": problem, "logged_in": _logged_in(request)}
    if out["logged_in"]:
        llm = get_llm()
        out.update(ai_problem=llm.configured, ai_model=llm.model, batch_size=llm.batch_size,
                   search_parts=SEARCH_PARTS, max_jobs_per_search=MAX_JOBS_PER_SEARCH,
                   db_problem=None if os.getenv("MONGODB_URI", "").strip() else
                   "MONGODB_URI is not set. Add your MongoDB connection string in Vercel's Environment Variables.")
    return JSONResponse(out)


async def login(request: Request):
    problem = _password_problem()
    if problem:
        return _error(problem, 503)
    try:
        given = str((await _json(request)).get("password") or "")
    except BadRequest as e:
        return _error(str(e), 400)
    if not hmac.compare_digest(given.encode(), _password().encode()):
        await asyncio.sleep(1)  # slows down guessing
        return _error("That password is not right.", 401)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, _new_token(), max_age=SESSION_SECONDS, httponly=True, secure=True,
                    samesite="strict", path="/")
    return resp


async def logout(request: Request):
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return resp


@protected
async def data(request: Request):
    """Everything the page shows: resume details, profile, latest results and applications."""
    return JSONResponse(await run_in_threadpool(lambda: get_store().snapshot()))


@protected
async def resume(request: Request):
    """Body: the raw file. Query: ?name=resume.pdf. Saves the file and its text; clears the old profile."""
    name = request.query_params.get("name", "")[:200]
    body = await request.body()
    if len(body) > MAX_UPLOAD:
        raise BadRequest("That file is larger than 4 MB. Please upload a smaller resume file.")
    text = await run_in_threadpool(extract_text, name, body)
    if not text:
        raise BadRequest("No text could be read from this file. If it's a scanned PDF, please upload the "
                         "Word (.docx) version, or a PDF saved from Word or Google Docs.")
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    await run_in_threadpool(lambda: get_store().save_resume(name, content_type, body, text))
    return JSONResponse({"name": name, "chars": len(text)})


@protected
async def resume_file(request: Request):
    """Download the resume file you uploaded."""
    doc = await run_in_threadpool(lambda: get_store().resume_file())
    if not doc:
        raise NotFound("No resume saved yet.")
    filename = quote(doc.get("name") or "resume")
    return Response(bytes(doc["data"]), media_type=doc.get("content_type") or "application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})


@protected
async def forget_resume(request: Request):
    await run_in_threadpool(lambda: get_store().forget_resume())
    return JSONResponse({"ok": True})


@protected
async def analyze(request: Request):
    body = await _json(request)
    roles = str(body.get("roles") or "")[:500]
    store = get_store()
    resume_text, _ = await run_in_threadpool(_resume_and_profile, store, False)
    profile = await run_in_threadpool(ai.analyze_resume, _ready_llm(), resume_text, roles)
    keywords = normalize_keywords(profile.search_keywords + roles.split(","))
    await run_in_threadpool(store.save_profile, profile.model_dump(), keywords, roles)
    return JSONResponse({"profile": profile.model_dump(), "keywords": keywords})


@protected
async def search(request: Request):
    """One slice of the job boards. Every job found is saved. The page calls part=0..search_parts-1."""
    body = await _json(request)
    try:
        part = int(body.get("part", -1))
    except (TypeError, ValueError):
        part = -1
    if not 0 <= part < SEARCH_PARTS:
        raise BadRequest("Unknown search part.")
    raw_kw = body.get("keywords") if isinstance(body.get("keywords"), list) else []
    keywords = normalize_keywords([str(k)[:80] for k in raw_kw])[:MAX_KEYWORDS] or DEFAULT_KEYWORDS
    include_remote = bool(body.get("include_remote", True))
    store = get_store()
    prof = await run_in_threadpool(store.profile)
    skills = (prof or {}).get("profile", {}).get("skills", [])

    found = await run_in_threadpool(search_part, keywords, include_remote, part, SEARCH_PARTS)
    jobs, kept = [], []
    for j in found:
        if j.extra.get("visa") == "no":  # H-1B sponsorship is required
            continue
        kept.append(j)
        d = j.to_dict()
        d["order"] = [int(x) for x in scan_order(d, keyword_overlap(j.title + " " + j.description, skills))]
        d["tags"] = tags_for(d)
        d["visa_label"] = visa_label(j.extra)
        d["description"] = j.description[:ai.MAX_DESC_CHARS]  # all the AI reads; keeps storage small
        jobs.append(d)
    await run_in_threadpool(store.upsert_jobs, jobs)
    # The page only needs enough to rank and de-duplicate; the full jobs are already saved.
    return JSONResponse({"jobs": [{"id": d["id"], "company": d["company"], "title": d["title"], "order": d["order"],
                                   "dlen": len(j.description)} for d, j in zip(jobs, kept)]})


@protected
async def save_search(request: Request):
    """Remember which jobs this search will score, so the page can show them again later."""
    body = await _json(request)
    job_ids = _ids(body, "job_ids", MAX_JOBS_PER_SEARCH)
    keywords = normalize_keywords([str(k)[:80] for k in body.get("keywords") or []])[:MAX_KEYWORDS]
    try:
        total = max(0, int(body.get("total_found", 0)))
    except (TypeError, ValueError):
        total = 0
    store = get_store()
    await run_in_threadpool(store.save_keywords, keywords)
    await run_in_threadpool(store.set_last_search, keywords, bool(body.get("include_remote", True)), total, job_ids)
    jobs = await run_in_threadpool(store.jobs_by_ids, job_ids)
    for d in jobs.values():
        d.pop("_id", None)
        for k in ("first_seen_at", "last_seen_at", "scored_at", "letter_at"):
            d.pop(k, None)
    return JSONResponse({"jobs": jobs})


@protected
async def score(request: Request):
    body = await _json(request)
    ids = _ids(body, "job_ids", MAX_JOBS_PER_SCORE)
    store = get_store()
    resume_text, profile = await run_in_threadpool(_resume_and_profile, store)
    found = await run_in_threadpool(store.jobs_by_ids, ids)
    jobs = [_job(found[i]) for i in ids if i in found]
    if not jobs:
        raise NotFound("Those jobs aren't saved. Please search again.")
    scores = await run_in_threadpool(ai.score_jobs, _ready_llm(), resume_text, profile, jobs)
    out = {k: v.model_dump() for k, v in scores.items()}
    await run_in_threadpool(store.save_scores, out)
    return JSONResponse({"scores": out})


@protected
async def cover_letter(request: Request):
    body = await _json(request)
    jid = _job_id(body)
    store = get_store()
    resume_text, profile = await run_in_threadpool(_resume_and_profile, store)
    found = await run_in_threadpool(store.jobs_by_ids, [jid])
    if jid not in found:
        raise NotFound("That job isn't saved. Please search again.")
    letter = await run_in_threadpool(ai.cover_letter, _ready_llm(), resume_text, profile, _job(found[jid]))
    await run_in_threadpool(store.save_letter, jid, letter)
    return JSONResponse({"letter": letter})


@protected
async def applications(request: Request):
    """Change the tracker. Body: {"action": "mark"|"status"|"remove"|"import", ...}."""
    body = await _json(request)
    action = body.get("action")
    store = get_store()
    if action == "mark":
        jid = _job_id(body)
        found = await run_in_threadpool(store.jobs_by_ids, [jid])
        if jid not in found:
            raise NotFound("That job isn't saved. Please search again.")
        await run_in_threadpool(store.mark_application, {**found[jid], "id": jid}, "Applied")
    elif action == "status":
        status_ = body.get("status")
        if status_ not in STATUSES:
            raise BadRequest("Unknown status.")
        if not await run_in_threadpool(store.set_application_status, _job_id(body), status_):
            raise NotFound("That application isn't saved anymore.")
    elif action == "remove":
        await run_in_threadpool(store.remove_application, _job_id(body))
    elif action == "import":
        apps = body.get("applications")
        if not isinstance(apps, dict):
            raise BadRequest("That file doesn't look like an applications export.")
        count = await run_in_threadpool(store.import_applications, apps)
        return JSONResponse({"imported": count, "applications": await run_in_threadpool(store.applications)})
    else:
        raise BadRequest("Unknown action.")
    return JSONResponse({"applications": await run_in_threadpool(store.applications)})


app = Starlette(routes=[
    Route("/api/status", status, methods=["GET"]),
    Route("/api/login", login, methods=["POST"]),
    Route("/api/logout", logout, methods=["POST"]),
    Route("/api/data", data, methods=["GET"]),
    Route("/api/resume", resume, methods=["POST"]),
    Route("/api/resume/file", resume_file, methods=["GET"]),
    Route("/api/resume/forget", forget_resume, methods=["POST"]),
    Route("/api/analyze", analyze, methods=["POST"]),
    Route("/api/search", search, methods=["POST"]),
    Route("/api/searches", save_search, methods=["POST"]),
    Route("/api/score", score, methods=["POST"]),
    Route("/api/cover-letter", cover_letter, methods=["POST"]),
    Route("/api/applications", applications, methods=["POST"]),
])
