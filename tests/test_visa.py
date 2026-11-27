"""H-1B sponsorship detection, Hacker News parsing and ranking (all offline)."""
from jobhelper import priority, sources, visa


def test_posting_status():
    no = [
        "We are unable to sponsor visas for this position.",
        "Candidates must be authorized to work in the US without the need for current or future sponsorship.",
        "This role does not offer visa sponsorship.",
        "Applicants must be a U.S. citizen.",
        "An active Secret clearance is required.",
        "Visa sponsorship is not available for this role.",
    ]
    yes = ["Visa sponsorship is available.", "We will sponsor H-1B visas.", "Acme | Data Engineer | Houston, TX | VISA | https://a.co"]
    for t in no:
        assert visa.posting_status(t) == "no", t
    for t in yes:
        assert visa.posting_status(t) == "yes", t
    assert visa.posting_status("Great benefits and a 401k.") == "unknown"


def test_company_matching(monkeypatch):
    monkeypatch.setattr(visa, "sponsor_list", lambda: {"baker hughes": 32, "shell exploration and production": 19,
                                                       "williams college": 24, "linear": 6})
    assert visa.normalize_company("Baker Hughes Company") == "baker hughes"
    assert visa.past_h1b_approvals("Baker Hughes") == 32
    assert visa.past_h1b_approvals("Shell") == 19            # via alias to the legal name
    assert visa.past_h1b_approvals("Williams") == 0          # no loose prefix match to Williams College
    assert visa.past_h1b_approvals("Linear") == 0            # alias points at Linear's real legal name


def test_fetch_hn(monkeypatch):
    thread = {"children": [
        {"id": 1, "created_at": "2026-11-02T00:00:00Z",
         "text": "Acme Energy | Senior Data Engineer | Houston, TX | ONSITE | VISA | https://acme.example/jobs<p>We build pipelines."},
        {"id": 2, "created_at": "2026-11-02T00:00:00Z",
         "text": "Other | AI Engineer | REMOTE (US Citizenship Required)<p>Must be a U.S. citizen."},
        {"id": 3, "created_at": "2026-11-02T00:00:00Z", "text": "Euro | Data Engineer | Berlin | ONSITE<p>x"},
        {"id": 4, "created_at": "2026-11-02T00:00:00Z", "text": "Sales Co | Account Executive | REMOTE (US)<p>x"},
    ]}

    def fake_get(url, params=None):
        if "search_by_date" in url:
            return {"hits": [{"objectID": "99", "title": "Ask HN: Who is hiring? (November 2026)"}]}
        return thread

    monkeypatch.setattr(sources, "_get_json", fake_get)
    jobs = sources.fetch_hn(["data engineer", "ai engineer"], include_remote=True, threads=1)
    assert [j.company for j in jobs] == ["Acme Energy", "Other"]
    assert jobs[0].apply_url == "https://acme.example/jobs" and "Houston" in jobs[0].location
    assert visa.posting_status(jobs[0].description) == "yes"
    assert visa.posting_status(jobs[1].description) == "no"


def test_priority_prefers_sponsors_and_drops_no_sponsorship():
    base = {"title": "Data Engineer", "company": "Acme", "location": "Houston, TX", "description": "Spark pipelines"}
    sponsor = {**base, "visa": "yes", "h1b_history": 0}
    unknown = {**base, "visa": "unknown", "h1b_history": 0}
    blocked = {**base, "visa": "no", "h1b_history": 50}
    assert "Sponsors visa" in priority.tags_for(sponsor) and "No sponsorship" in priority.tags_for(blocked)
    assert priority.priority_score(sponsor, 70) > priority.priority_score(unknown, 70) > priority.priority_score(blocked, 70)
    assert priority.scan_order(blocked, 5) < priority.scan_order(unknown, 0)


def test_energy_tag_ignores_generic_pipeline_words():
    job = {"title": "Data Engineer", "company": "Coinbase", "location": "Remote - US", "visa": "unknown",
           "description": "Own upstream and downstream data dependencies.", "domain_match": "differs from energy"}
    assert "Oil & Gas / Energy" not in priority.tags_for(job)
