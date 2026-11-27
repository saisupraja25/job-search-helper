"""Web API for the Vercel version of Job Search Helper: the website you see.

The scheduled agent (agent.py, run by GitHub Actions) finds and scores jobs and saves them to MongoDB. This API
reads them from the same database for the page in public/, and saves what you do there: your master resumes,
search locations, jobs you mark applied or discard, application statuses, and the resume you applied with.
See jobhelper/store.py for how everything is stored.

Everything except /api/status and /api/login needs the password in the APP_PASSWORD environment variable.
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
from datetime import date, time as datetime_time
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
from jobhelper.models import Job, ResumeProfile  # noqa: E402
from jobhelper.resume import ResumeError, extract_text  # noqa: E402
from jobhelper.store import JOB_STATES, SLOTS, STATUSES, Store, StoreNotConfigured, clean  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("api")

COOKIE = "jsh_session"
SESSION_SECONDS = 7 * 24 * 3600
MIN_PASSWORD = 12
MAX_UPLOAD = 4 * 1024 * 1024  # Vercel refuses request bodies over 4.5 MB
MAX_JSON = 1024 * 1024
PAGE_SIZE = 100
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
            base_url=(os.getenv("LLM_BASE_URL") or ai.PRESETS["groq"][0]).strip(),
            api_key=os.getenv("LLM_API_KEY", "").strip(),
            model=(os.getenv("LLM_MODEL") or ai.PRESETS["groq"][1]).strip(),
            batch_size=max(1, int(os.getenv("LLM_BATCH_SIZE", "3") or 3)),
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


def _job(raw: dict) -> Job:
    return Job(**{k: (bool(raw.get(k)) if k == "remote" else str(raw.get(k) or "")) for k in JOB_FIELDS},
               extra=raw.get("extra") or {})




def _flag(request: Request, name: str) -> bool:
    return request.query_params.get(name, "") in ("1", "true", "yes")


def _int(value, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _iso_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as e:
        raise BadRequest("Dates must use YYYY-MM-DD format.") from e


def _slot(value) -> str:
    slot = str(value or "")
    if slot not in SLOTS:
        raise BadRequest("Unknown resume slot.")
    return slot


def _master_summary(m: dict) -> dict:
    prof = m.get("profile") or {}
    return {"slot": m["_id"], "label": m.get("label") or m.get("name"), "name": m.get("name"),
            "size": m.get("size", 0), "stored_size": m.get("stored_size", 0),
            "uploaded_at": clean(m.get("uploaded_at")), "analyzed": m.get("profile_hash") == m.get("text_hash"),
            "headline": prof.get("headline", ""), "skills": (prof.get("skills") or [])[:20],
            "keywords": prof.get("search_keywords") or []}


def _job_view(d: dict, masters: dict[str, dict], last_search) -> dict:
    """A saved job, with its score for each current master resume."""
    scores = d.get("scores") or {}
    by_resume = []
    for slot, m in sorted(masters.items()):
        s = scores.get(m["text_hash"])
        if s:
            by_resume.append({"slot": slot, "label": m.get("label") or m.get("name"), **clean(s)})
    out = clean({k: v for k, v in d.items() if k not in ("scores", "_id", "cover_letters")})
    out["id"] = d["_id"]
    out["by_resume"] = by_resume
    out["closed"] = bool(last_search and d.get("last_seen_at") and d["last_seen_at"] < last_search)
    out["is_new"] = bool(last_search and d.get("first_seen_at") and d["first_seen_at"] >= last_search)
    return out


async def _upload(request: Request) -> tuple[str, bytes]:
    name = request.query_params.get("name", "")[:200]
    body = await request.body()
    if len(body) > MAX_UPLOAD:
        raise BadRequest("That file is larger than 4 MB. Please upload a smaller resume file.")
    if not body:
        raise BadRequest("The file was empty.")
    return name, body


def _download(name: str, content_type: str, data: bytes) -> Response:
    return Response(data, media_type=content_type or "application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name or 'resume')}"})


# ---- Endpoints -----------------------------------------------------------------------------


async def status(request: Request):
    problem = _password_problem()
    out = {"password_problem": problem, "logged_in": _logged_in(request)}
    if out["logged_in"]:
        llm = get_llm()
        out.update(ai_problem=llm.configured, ai_model=llm.model, page_size=PAGE_SIZE,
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
    """Master resumes, the agent's latest run, search locations, job counts and applications."""
    def build():
        store = get_store()
        run = store.last_run()
        settings = store.search_settings()
        return {"masters": [_master_summary(m) for _, m in sorted(store.masters().items())],
                "last_run": clean({k: v for k, v in run.items() if k != "_id"}) if run else None,
                "last_searched": clean(store.last_searched()), "counts": store.counts(settings["locations"]),
                "applications": store.applications(), "search_settings": settings}
    return JSONResponse(await run_in_threadpool(build))


@protected
async def jobs(request: Request):
    """Saved jobs, best first. ?state=new|applied|discarded plus filters."""
    q = request.query_params
    state = q.get("state", "new")
    if state not in JOB_STATES:
        raise BadRequest("Unknown job list.")

    def build():
        store = get_store()
        last_search = store.last_searched()
        settings = store.search_settings()
        same_scope = settings["locations"] == store.last_search_locations()
        active_search = last_search if same_scope else None
        posted_after = _iso_date(q.get("posted_after"))
        posted_before = _iso_date(q.get("posted_before"))
        if posted_after and posted_before and posted_after > posted_before:
            raise BadRequest("The start date must be on or before the end date.")
        docs, total = store.list_jobs(
            state, min_score=_int(q.get("min"), 0, 0, 100),
            open_since=active_search if _flag(request, "hide_closed") else None,
            text=q.get("q", ""), locations=settings["locations"] if state == "new" else None,
            posted_after=posted_after, posted_before=posted_before,
            skip=_int(q.get("skip"), 0, 0, 100000), limit=PAGE_SIZE)
        masters = store.masters()
        return {"jobs": [_job_view(d, masters, active_search) for d in docs], "total": total}
    return JSONResponse(await run_in_threadpool(build))


@protected
async def search_settings(request: Request):
    store = get_store()
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.search_settings))

    body = await _json(request)
    locations = body.get("locations")
    if not isinstance(locations, list) or len(locations) > 20:
        raise BadRequest("Provide up to 20 locations as a list of strings.")
    normalized = []
    seen = set()
    for location in locations:
        if not isinstance(location, str):
            raise BadRequest("Each location must be text.")
        location = " ".join(location.split())
        if len(location) > 100:
            raise BadRequest("Each location must be 100 characters or fewer.")
        if location and location.casefold() not in seen:
            normalized.append(location)
            seen.add(location.casefold())
    current = await run_in_threadpool(store.search_settings)
    scheduled_time = body.get("scheduled_time", current["scheduled_time"])
    if not isinstance(scheduled_time, str):
        raise BadRequest("Choose a whole-hour time in HH:00 format (America/Chicago).")
    try:
        parsed_time = datetime_time.fromisoformat(scheduled_time)
    except ValueError as e:
        raise BadRequest("Choose a whole-hour time in HH:00 format (America/Chicago).") from e
    if parsed_time.minute or parsed_time.second or parsed_time.microsecond \
            or scheduled_time != parsed_time.strftime("%H:%M"):
        raise BadRequest("Choose a whole-hour time in HH:00 format (America/Chicago).")
    return JSONResponse(await run_in_threadpool(store.save_search_settings, normalized, scheduled_time))


@protected
async def notifications(request: Request):
    """New, high-fit postings found in the most recent scan."""
    def build():
        store = get_store()
        last_search = store.last_searched()
        settings = store.search_settings()
        if not last_search or settings["locations"] != store.last_search_locations():
            return {"jobs": [], "total": 0}
        docs, total = store.high_fit_new_jobs(last_search, locations=settings["locations"])
        masters = store.masters()
        return {"jobs": [_job_view(d, masters, last_search) for d in docs], "total": total}
    return JSONResponse(await run_in_threadpool(build))


@protected
async def job_status(request: Request):
    body = await _json(request)
    state = body.get("status")
    if state not in JOB_STATES:
        raise BadRequest("Unknown job status.")
    job = await run_in_threadpool(lambda: get_store().set_job_status(_job_id(body), state))
    if not job:
        raise NotFound("That job isn't saved anymore.")
    return JSONResponse({"ok": True})


@protected
async def upload_master(request: Request):
    """Body: the raw file. Query: ?slot=1|2&name=resume.pdf&label=AI%20Engineer."""
    slot = _slot(request.query_params.get("slot"))
    label = request.query_params.get("label", "")[:80].strip()
    name, body = await _upload(request)
    text = await run_in_threadpool(extract_text, name, body)
    if not text:
        raise BadRequest("No text could be read from this file. If it's a scanned PDF, please upload the "
                         "Word (.docx) version, or a PDF saved from Word or Google Docs.")
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"

    def save():
        store = get_store()
        doc = store.save_master(slot, label, name, content_type, body, text)
        store.rerank()  # a different resume: its scores (if any) replace the old one's straight away
        return _master_summary(doc)
    return JSONResponse({"master": await run_in_threadpool(save)})


@protected
async def rename_master(request: Request):
    body = await _json(request)
    label = str(body.get("label") or "")[:80].strip()
    if not label:
        raise BadRequest("Please enter a name.")
    await run_in_threadpool(lambda: get_store().rename_master(_slot(body.get("slot")), label))
    return JSONResponse({"ok": True})


@protected
async def master_file(request: Request):
    found = await run_in_threadpool(lambda: get_store().master_file(_slot(request.query_params.get("slot"))))
    if not found:
        raise NotFound("No resume saved in that slot.")
    doc, data_ = found
    return _download(doc.get("name"), doc.get("content_type"), data_)


@protected
async def delete_master(request: Request):
    body = await _json(request)
    slot = _slot(body.get("slot"))

    def remove():
        store = get_store()
        store.delete_master(slot)
        store.rerank()
    await run_in_threadpool(remove)
    return JSONResponse({"ok": True})


@protected
async def cover_letter(request: Request):
    body = await _json(request)
    jid = _job_id(body)
    slot = _slot(body.get("slot"))
    store = get_store()
    masters = await run_in_threadpool(lambda: store.masters(with_text=True))
    m = masters.get(slot)
    if not m:
        raise BadRequest("That master resume isn't uploaded.")
    if not m.get("profile"):
        raise BadRequest("This resume hasn't been read by the scheduled agent yet. Please try after its next run.")
    found = await run_in_threadpool(store.job, jid)
    if not found:
        raise NotFound("That job isn't saved anymore.")
    letter = await run_in_threadpool(ai.cover_letter, _ready_llm(), m["text"][:ai.MAX_RESUME_CHARS],
                                     ResumeProfile.model_validate(m["profile"]), _job(found))
    await run_in_threadpool(store.save_letter, jid, m["text_hash"], letter)
    return JSONResponse({"letter": letter})


@protected
async def saved_letter(request: Request):
    """A cover letter written earlier for this job and resume, if any."""
    jid = request.query_params.get("job_id", "")
    slot = _slot(request.query_params.get("slot"))

    def find():
        store = get_store()
        m = store.masters().get(slot)
        doc = store.db.jobs.find_one({"_id": jid}, {"cover_letters": 1})
        return ((doc or {}).get("cover_letters") or {}).get(m["text_hash"]) if m else None
    return JSONResponse({"letter": await run_in_threadpool(find)})


@protected
async def applications(request: Request):
    """Change the tracker. Body: {"action": "status"|"remove"|"import", ...}."""
    body = await _json(request)
    action = body.get("action")
    store = get_store()
    if action == "status":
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


@protected
async def upload_application_resume(request: Request):
    """The resume you applied with. Body: the raw file. Query: ?job_id=...&name=resume.pdf"""
    jid = request.query_params.get("job_id", "")[:300]
    if not jid:
        raise BadRequest("Missing job id.")
    name, body = await _upload(request)
    if not name.lower().endswith((".pdf", ".docx", ".doc", ".txt", ".rtf", ".odt")):
        raise BadRequest("Please upload a PDF, Word or text file.")
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    info = await run_in_threadpool(lambda: get_store().attach_resume(jid, name, content_type, body))
    if not info:
        raise NotFound("Mark the job as applied first.")
    return JSONResponse({"resume": clean(info)})


@protected
async def application_resume_file(request: Request):
    found = await run_in_threadpool(lambda: get_store().application_resume(request.query_params.get("job_id", "")))
    if not found:
        raise NotFound("No resume saved for this application.")
    doc, data_ = found
    return _download(doc.get("name"), doc.get("content_type"), data_)


@protected
async def delete_application_resume(request: Request):
    body = await _json(request)
    await run_in_threadpool(lambda: get_store().delete_application_resume(_job_id(body)))
    return JSONResponse({"ok": True})


app = Starlette(routes=[
    Route("/api/status", status, methods=["GET"]),
    Route("/api/login", login, methods=["POST"]),
    Route("/api/logout", logout, methods=["POST"]),
    Route("/api/data", data, methods=["GET"]),
    Route("/api/jobs", jobs, methods=["GET"]),
    Route("/api/search-settings", search_settings, methods=["GET", "POST"]),
    Route("/api/notifications", notifications, methods=["GET"]),
    Route("/api/jobs/status", job_status, methods=["POST"]),
    Route("/api/masters", upload_master, methods=["POST"]),
    Route("/api/masters/label", rename_master, methods=["POST"]),
    Route("/api/masters/file", master_file, methods=["GET"]),
    Route("/api/masters/delete", delete_master, methods=["POST"]),
    Route("/api/cover-letter", cover_letter, methods=["POST"]),
    Route("/api/cover-letter", saved_letter, methods=["GET"]),
    Route("/api/applications", applications, methods=["POST"]),
    Route("/api/applications/resume", upload_application_resume, methods=["POST"]),
    Route("/api/applications/resume", application_resume_file, methods=["GET"]),
    Route("/api/applications/resume/delete", delete_application_resume, methods=["POST"]),
])
