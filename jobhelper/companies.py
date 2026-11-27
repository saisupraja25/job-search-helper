"""Companies whose public job boards are searched.

These use official, public job-board APIs (Greenhouse, Lever, Ashby) that companies
publish so their openings can be listed elsewhere. No login or scraping of HTML pages.

Each slug was checked on 2026-11-06 to return jobs. Companies change ATS providers
over time; a slug that stops working is skipped automatically (and logged).
Add your own: find a company's careers page URL, e.g.
  boards.greenhouse.io/<slug>, jobs.lever.co/<slug>, jobs.ashbyhq.com/<slug>
"""

GREENHOUSE = [
    # Houston / Texas presence or energy-tech
    "fervoenergy", "samsara", "mongodb", "purestorage", "newrelic", "verkada", "rubrik",
    # Data / AI / infra companies with many remote-US engineering roles
    "databricks", "datadog", "elastic", "fivetran", "grafanalabs", "starburst", "dataiku",
    "collibra", "snorkelai", "scaleai", "anthropic", "labelbox", "cockroachlabs", "sumologic",
    "gitlab", "cloudflare", "twilio", "pagerduty", "launchdarkly", "mixpanel", "vercel", "netlify",
    "stripe", "coinbase", "brex", "affirm", "sofi", "chime", "galileo",
    "airbnb", "reddit", "pinterest", "figma", "instacart", "flexport", "dropbox", "discord", "asana",
    "roblox", "epicgames", "zscaler", "axon", "toast",
    "waymo", "torcrobotics", "kodiak",
    "oscar", "komodohealth", "flatironhealth",
    # Startups and scale-ups (checked 2026-11-07). Cognite and C3 AI hire in Houston for energy/industrial AI.
    "cognite", "c3iot", "ionq", "nuro", "togetherai", "gusto", "mercury", "sigmacomputing", "cresta",
    "assemblyai", "eudia", "redwoodmaterials", "lunarenergy", "quaise", "amperon", "rigup", "watershed",
]

LEVER = [
    "shieldai", "aledade", "outreach", "zoox",
    "palantir", "arcadia", "voltus", "goodleap", "kpler", "tagup",
]

# Large Houston-area employers whose careers sites run on Workday. Each entry is
# (tenant, server, site), taken from the careers URL:  https://<tenant>.<server>.myworkdayjobs.com/<site>
# We read the same public job-list data the careers page itself loads (no login), at low volume.
# Checked 2026-11-06. To add one, open the company's careers site and copy those three parts.
WORKDAY = [
    ("chevron", "wd5", "jobs", "Chevron"),
    ("hpe", "wd5", "Jobsathpe", "Hewlett Packard Enterprise"),
    ("bakerhughes", "wd5", "BakerHughes", "Baker Hughes"),
    ("shell", "wd3", "ShellCareers", "Shell"),
    ("conocophillips", "wd1", "External", "ConocoPhillips"),
    ("kbr", "wd5", "KBR_Careers", "KBR"),
    ("sysco", "wd5", "syscocareers", "Sysco"),
    ("enbridge", "wd3", "enbridge_careers", "Enbridge"),
    ("williams", "wd5", "External", "Williams"),
    ("aig", "wd1", "aig", "AIG"),
]

ASHBY = [
    "cohere", "elevenlabs", "zip", "hex", "plaid", "ramp", "supabase", "posthog",
    "weaviate", "airbyte",
    # AI / data startups (checked 2026-11-07)
    "perplexity", "openai", "langchain", "pinecone", "llamaindex", "writer", "harvey", "sierra", "decagon",
    "anyscale", "modal", "baseten", "replit", "cursor", "vanta", "notion", "linear", "clickhouse", "motherduck",
    "astronomer", "prefect", "montecarlodata", "atlan", "deepgram", "abridge", "tennr", "synthesia",
    # Energy-tech startups
    "formenergy", "krakentech", "span", "lunar", "crusoe", "aurorasolar",
]

# Lever/Ashby only give us the board's slug; these are the companies' real names
# (used for display and for matching H-1B sponsorship records).
NAMES = {
    "formenergy": "Form Energy", "krakentech": "Kraken Technologies", "aurorasolar": "Aurora Solar",
    "lunar": "Lunar Energy", "elevenlabs": "ElevenLabs", "posthog": "PostHog", "llamaindex": "LlamaIndex",
    "langchain": "LangChain", "openai": "OpenAI", "montecarlodata": "Monte Carlo", "clickhouse": "ClickHouse",
    "motherduck": "MotherDuck", "goodleap": "GoodLeap", "shieldai": "Shield AI", "tagup": "Tagup",
    "kpler": "Kpler", "arcadia": "Arcadia", "voltus": "Voltus", "palantir": "Palantir",
}

# Startups and young growth companies, tagged "Startup" in results. Jobs from Hacker News
# "Who is hiring" are startups too.
STARTUPS = {
    "fervoenergy", "cognite", "c3iot", "ionq", "togetherai", "mercury", "sigmacomputing", "cresta", "assemblyai",
    "eudia", "redwoodmaterials", "lunarenergy", "quaise", "amperon", "rigup", "watershed", "arcadia", "voltus",
    "goodleap", "tagup", "kpler", "shieldai", "snorkelai", "scaleai", "labelbox", "starburst", "dataiku", "fivetran",
    "vercel", "netlify", "brex", "figma", "kodiak", "torcrobotics", "komodohealth",
    "cohere", "elevenlabs", "zip", "hex", "ramp", "supabase", "posthog", "weaviate", "airbyte",
    "perplexity", "openai", "langchain", "pinecone", "llamaindex", "writer", "harvey", "sierra", "decagon",
    "anyscale", "modal", "baseten", "replit", "cursor", "vanta", "notion", "linear", "clickhouse", "motherduck",
    "astronomer", "prefect", "montecarlodata", "atlan", "deepgram", "abridge", "tennr", "synthesia",
    "formenergy", "krakentech", "span", "lunar", "crusoe", "aurorasolar",
}
