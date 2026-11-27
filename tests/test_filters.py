from jobhelper.filters import (
    DEFAULT_KEYWORDS, html_to_text, is_houston, is_remote_us, keyword_overlap, location_ok, title_ok,
)


def test_houston_detected():
    assert is_houston("Houston, TX")
    assert is_houston("Hybrid - Houston, Texas, United States")
    assert is_houston("The Woodlands, TX")
    assert not is_houston("Austin, TX")


def test_remote_us():
    assert is_remote_us("Remote - US")
    assert is_remote_us("Remote, United States")
    assert is_remote_us("Remote")
    assert is_remote_us("Remote - Texas")
    assert is_remote_us("Remote - US or Canada")
    assert not is_remote_us("Remote - Canada")
    assert not is_remote_us("Remote, India")
    assert not is_remote_us("London or Remote")  # 'or' must not count as Oregon
    assert not is_remote_us("New York, NY")  # not remote
    assert is_remote_us("New York, NY", remote_flag=True, country="USA")
    assert not is_remote_us("Toronto", remote_flag=True, country="CA")
    assert is_remote_us("Remote - Seattle")
    assert is_remote_us("Remote - SF Bay Area")
    assert is_remote_us("Remote - NYC")
    assert is_remote_us("Remote - California")
    assert is_remote_us("Remote - NY")
    assert is_remote_us("Remote, CA, WA, US")
    assert is_remote_us("Remote, New York, United States, AMER")
    assert is_remote_us("Remote, Global")
    assert is_remote_us("Remote-Friendly, United States")
    assert is_remote_us("Remote-Friendly (Travel-Required) | San Francisco, CA")
    assert is_remote_us("Remote, Canada; Remote, United States")
    assert is_remote_us("Ann Arbor, MI, Remote - US")
    assert is_remote_us("San Francisco / United States / New York (Remote)")
    assert is_remote_us("United States (Remote)")


def test_location_ok_respects_remote_toggle():
    assert location_ok("Houston, TX", include_remote=False)
    assert location_ok("San Francisco, CA", include_remote=False)
    assert not location_ok("Remote - US", include_remote=False)
    assert location_ok("Remote - US", include_remote=True)
    assert not location_ok("London, UK", include_remote=True)


def test_location_ok_defaults_to_all_us_and_supports_custom_locations():
    assert not location_ok("London, UK", True, locations=[])
    assert location_ok("Austin, TX", True, locations=[])
    assert location_ok("Seattle, Washington", True, locations=[])
    assert location_ok("Remote - California", True, locations=[])
    assert not location_ok("Remote - Canada", True, locations=[])
    assert location_ok("Austin, TX", False, locations=["Austin, TX"])
    assert location_ok("Remote", False, remote_flag=True, country="Canada", locations=["Canada"])
    assert not location_ok("Toronto, Canada", True, locations=["Austin, TX"])
    assert location_ok("Houston, TX", False)


def test_title_matching():
    kws = DEFAULT_KEYWORDS
    assert title_ok("Senior Data Engineer", kws)
    assert title_ok("Software Engineer II, Backend", kws)
    assert title_ok("Engineer, Data Platform", kws)
    assert title_ok("Machine Learning Engineer - LLMs", kws)
    assert title_ok("AI Engineer, Customer Success", kws)
    assert not title_ok("Engineering Manager, Data", kws)
    assert not title_ok("Account Executive", kws)
    assert not title_ok("Data Analyst", kws)
    assert not title_ok("Sales Engineer", kws)
    assert not title_ok("Data Center Mechanical Engineer", kws)
    assert title_ok("Engineering Manager", ["engineering manager"])
    assert title_ok("Senior Software  Engineer", kws)  # extra spaces


def test_html_to_text_handles_greenhouse_escaping():
    raw = "&lt;p&gt;Build &lt;strong&gt;pipelines&lt;/strong&gt;&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;"
    text = html_to_text(raw)
    assert "Build" in text and "pipelines" in text and "- Python" in text
    assert "<" not in text


def test_keyword_overlap():
    assert keyword_overlap("We use Python, Spark and AWS.", ["Python", "Spark", "Go", "C++"]) == 2
    assert keyword_overlap("Experience with C++ required", ["C++"]) == 1
    assert keyword_overlap("Golang", ["Go"]) == 0
