"""The single AI connection, tested against a fake OpenAI-compatible server (no key, no cost)."""
import json
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from jobhelper import llm as ai
from jobhelper.models import Job, ResumeProfile

PROFILE = {"name": "Test Person", "headline": "Data engineer", "years_experience": 3, "seniority": "mid",
           "skills": ["Python", "SQL"], "target_titles": ["Data Engineer"],
           "search_keywords": ["Data Engineer ", "ai engineer"], "summary": "s", "strengths": ["a"]}


class Fake(BaseHTTPRequestHandler):
    seen: list = []
    script: list = []  # queued (status, body, headers) replies; when empty, answer normally

    def log_message(self, *a):
        pass

    def _send(self, code, obj, headers=None):
        body = (obj if isinstance(obj, str) else json.dumps(obj)).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        req["_auth"] = self.headers.get("Authorization")
        Fake.seen.append(req)
        if Fake.script:
            return self._send(*Fake.script.pop(0))
        system = req["messages"][0]["content"]
        user = req["messages"][1]["content"]
        if "extract an accurate" in system:
            content = "```json\n" + json.dumps(PROFILE) + "\n```"  # some models wrap JSON in fences
        elif "Score each job" in system:
            ids = [l.split('"')[1] for l in user.splitlines() if l.startswith("<job job_id=")]
            content = json.dumps({"results": [{"job_id": i, "score": 130, "verdict": "great", "why": ["Python"],
                                               "gaps": [], "resume_tip": "t"} for i in ids]
                                  + [{"job_id": "invented", "score": 99, "verdict": "x", "why": [], "gaps": [], "resume_tip": ""}]})
        else:
            content = "<think>hmm</think>Dear team — I fit."
        self._send(200, {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 20}})


class QuickServer(HTTPServer):
    def server_bind(self):  # skip a reverse-DNS lookup that can take ~30s on macOS
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


@pytest.fixture
def llm(monkeypatch):
    Fake.seen, Fake.script = [], []
    srv = QuickServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)  # don't really wait out rate limits in tests
    yield ai.LLM(base_url=f"http://127.0.0.1:{srv.server_port}/v1", api_key="k", model="m", batch_size=3)
    srv.shutdown()


def jobs(n):
    return [Job(id=f"j{i}", title="Data Engineer", company="C", location="Houston, TX", url="u", apply_url="a",
                source="t", description="Python SQL") for i in range(n)]


def test_settings_check():
    assert ai.LLM("", "k", "m").configured
    assert "LLM_API_KEY" in ai.LLM("https://api.groq.com/openai/v1", "", "m").configured
    assert ai.LLM("http://localhost:11434/v1", "", "qwen2.5:3b").configured is None  # local needs no key


def test_analyze_resume_sends_key_and_schema(llm):
    p = ai.analyze_resume(llm, "Python SQL resume", "data engineer")
    assert isinstance(p, ResumeProfile) and p.search_keywords == ["data engineer", "ai engineer"]
    req = Fake.seen[0]
    assert req["_auth"] == "Bearer k" and req["model"] == "m"
    assert req["response_format"]["type"] == "json_schema"
    assert llm.input_tokens == 100 and llm.requests_made == 1


def test_scanned_pdf_message(llm):
    with pytest.raises(ai.AIError, match="scanned"):
        ai.analyze_resume(llm, "  ", "")


def test_falls_back_when_provider_rejects_json_schema(llm):
    Fake.script = [(400, {"error": {"message": "strict json_schema is not supported for this model"}}),
                   (400, {"error": {"message": "response_format json_schema is not supported"}}),
                   (400, {"error": {"message": "response_format type json_object not supported"}})]
    ai.analyze_resume(llm, "resume", "")
    rf = [r.get("response_format") for r in Fake.seen]
    assert rf[0]["json_schema"]["strict"] is True
    assert rf[0]["json_schema"]["schema"]["additionalProperties"] is False
    assert rf[1]["type"] == "json_schema" and "strict" not in rf[1]["json_schema"]
    assert rf[2]["type"] == "json_object"
    assert rf[3] is None
    ai.analyze_resume(llm, "resume", "")  # remembered: goes straight to plain mode
    assert "response_format" not in Fake.seen[4]


def test_repairs_malformed_batch_and_rescores_skipped_jobs(llm):
    good = {"job_id": "j0", "score": 70, "verdict": "Good match", "why": ["x"], "gaps": [], "resume_tip": "t"}
    body = {"choices": [{"message": {"content": json.dumps([{"results": [good, ""]}])}, "finish_reason": "stop"}]}
    Fake.script = [(200, body)]
    scores = ai.score_jobs(llm, "resume", ResumeProfile(**PROFILE), jobs(2))
    assert set(scores) == {"j0", "j1"}  # j1 was skipped in the batch, then scored on its own
    assert len(Fake.seen) == 2


def test_waits_out_per_minute_limit(llm):
    waits = []
    llm.on_wait = lambda s, why: waits.append(s)
    Fake.script = [(429, {"error": {"message": "Rate limit reached on tokens per minute (TPM). Please try again in 7.5s"}})]
    ai.analyze_resume(llm, "resume", "")
    assert waits == [8.5]


def test_daily_limit_gives_clear_message(llm):
    Fake.script = [(429, {"error": {"message": "Rate limit reached on requests per day (RPD): Limit 1000"}})]
    with pytest.raises(ai.AIError, match="today's free AI limit"):
        ai.analyze_resume(llm, "resume", "")


def test_bad_key_message(llm):
    Fake.script = [(401, {"error": {"message": "invalid api key"}})]
    with pytest.raises(ai.AIError, match="API key"):
        ai.analyze_resume(llm, "resume", "")


def test_score_batches_clamps_and_ignores_invented_ids(llm):
    seen = []
    scores = ai.score_jobs(llm, "resume", ResumeProfile(**PROFILE), jobs(7), progress=lambda p, m: seen.append(p))
    assert len(Fake.seen) == 3  # 3 + 3 + 1
    assert set(scores) == {f"j{i}" for i in range(7)}
    assert scores["j0"].score == 100 and scores["j0"].verdict == "Strong match"
    assert seen[-1] == 1.0


def test_too_large_request_is_split(llm):
    Fake.script = [(413, {"error": {"message": "Request too large for model on tokens per minute"}})]
    scores = ai.score_jobs(llm, "resume", ResumeProfile(**PROFILE), jobs(3))
    assert len(scores) == 3 and len(Fake.seen) == 3  # failed 3-job request, then 1 + 2


def test_cover_letter_cleanup(llm):
    letter = ai.cover_letter(llm, "resume", ResumeProfile(**PROFILE), jobs(1)[0])
    assert letter == "Dear team, I fit."


def test_unreachable_provider():
    with pytest.raises(ai.AIError, match="Could not connect"):
        ai.analyze_resume(ai.LLM("http://127.0.0.1:1/v1", "k", "m"), "resume", "")
