# Job Search Helper

Upload your resume and get a ranked list of matching jobs in **Houston, TX** (and optionally **remote US**),
with an explanation of why you fit, what's missing, and a tailored cover letter for any job you choose.

It runs on your own computer, in your web browser, or as an hourly agent on your Mac plus a password-protected website on Vercel (see below). All AI features use **one API key** for any
free AI provider you choose.

## What it does

1. **Reads your resume** (PDF, Word .docx, or .txt) and pulls out your skills, experience level,
   and the job titles you're a fit for. You can edit the titles.
2. **Searches jobs, no keys needed:**
   - **Houston employers' own careers sites** (Chevron, HPE, Baker Hughes, Shell, ConocoPhillips, KBR, Sysco,
     Enbridge, Williams, AIG). It uses each site's own Houston location filter.
   - **About 70 companies' job boards** on Greenhouse, Lever and Ashby (mostly remote-US tech roles, plus a few in Houston).
   - The full list is in `jobhelper/companies.py`, and you can add more there.
3. **Filters** to the Houston area (including Spring, The Woodlands, Sugar Land, Katy and more) and, if you want,
   remote jobs open to US candidates. Region-locked remote jobs like "Remote - Seattle" are left out.
4. **Ranks** jobs with AI: a 0-100 fit score, reasons, gaps, and a resume tip. Houston jobs are scored first.
5. **Writes a cover letter** for any job with one click, using only facts from your resume.
6. **Tracks your applications** (Applied → Interview → Offer) on the "My applications" tab.

## What it does *not* do

- **It does not submit applications for you.** You click "Open & apply", review the form, and submit it.
  Job sites forbid bots, auto-applying risks getting your accounts banned, and recruiters tend to filter out
  mass automated applications.
- **It cannot guarantee interviews.** It helps you spend your time on the jobs you're most likely to get.
- **It doesn't search LinkedIn or Indeed**, which don't allow automated access.

## Setup (one time, about 5 minutes)

You need Python 3.10 or newer (`python3 --version` to check).

```bash
cd job-search-helper
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-local.txt
cp .env.example .env
```

### Get one free AI key

Open `.env` in a text editor. It has ready-made blocks for these providers. Use one, paste your key, and save.

| Provider | Free limits (as published, Nov 2026) | Get a key |
|---|---|---|
| **Groq** (default, recommended) | Model `openai/gpt-oss-120b`: 30 requests/minute, 1,000 requests/day, 8,000 tokens/minute | https://console.groq.com/keys |
| Google Gemini | Free tier; limits vary by account (shown in AI Studio) | https://aistudio.google.com/apikey |
| OpenRouter `:free` models | 20 requests/minute, but only **50 requests/day** unless you've bought $10 of credits | https://openrouter.ai/keys |
| Ollama on your computer | No key and no limits, but slow on an 8 GB Mac. Set `LLM_BATCH_SIZE=1` | https://ollama.com/download/mac |

Any other provider with an "OpenAI-compatible" API works too: set `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY`.

**How far the free limits go:** reading your resume takes 1 request, scoring 15 jobs takes about 5 requests,
and each cover letter takes 1 request. On Groq's 1,000 requests a day, that's well over 50 full searches a day.
When a provider's per-minute limit is hit, the app waits automatically and tells you.

## Run it

```bash
source .venv/bin/activate
streamlit run streamlit_app.py
```

Your browser opens at http://localhost:8501. Upload your resume, click **Analyze my resume**, then **Find matching jobs**.
Stop it with `Ctrl+C` in the terminal.

## Privacy

- Your resume text is sent to the AI provider you configured, for analysis. Check your provider's privacy terms.
  For full privacy, use Ollama (it runs on your computer).
- **Desktop version:** your resume, scan results and tracker are saved locally in `data/` (ignored by git).
- **Web version:** your resume file and text, profile, jobs, scores, cover letters and tracker are saved in your
  MongoDB database. Anyone with your MongoDB password can read them, so keep it private and use a strong one.
- `.env` holds your key and is ignored by git. Never share that file.

## Notes and limits

- Free and smaller models are less precise than paid ones. Treat scores as a guide and read each posting.
- Each job description is cut to its first 2,500 characters before scoring, to stay within free-tier limits.
  The requirements come first; the cut part is usually benefits and legal text.
- Scanned-image PDFs can't be read. Upload the Word version, or a PDF saved from Word or Google Docs.
- Houston energy companies post relatively few software and data engineering roles at any given time.
  If you're open to related roles (for example "cloud engineer" or "data scientist"), add them in the
  job-titles box after analyzing your resume.
- If a company changes its careers system, that company is skipped automatically. You can update or add
  companies in `jobhelper/companies.py`.

## The hourly agent and the website

There are two parts, and they share one MongoDB database:

- **The hourly agent** (`agent.py`) runs on your Mac every hour. It reads your two master resumes from the
  database, searches about 180 company job boards plus Hacker News, scores new jobs against **each** resume,
  and saves everything to the database.
- **The website** (`api/` and `public/`, hosted on Vercel) shows the jobs in the database and saves what you do:
  mark a job applied (and upload the resume you sent), discard it, track the application, and draft cover letters.
  It doesn't search for jobs itself.

### How your data is stored

Everything is in the `job_search_helper` database (the full description is at the top of `jobhelper/store.py`):

| Collection | What's in it |
|---|---|
| `masters` | Your two master resumes (`_id` "1" and "2"): the file, its text, its name, and what the AI read from it |
| `jobs` | One document per job found: the posting, tags (Houston, energy, AI, data, startup), H-1B info, when it was first and last seen, the AI's score **for each resume**, the best score, the ranking, its status (`new`, `applied` or `discarded`), and cover letters |
| `applications` | Jobs you applied to: status (Applied, Interview, Offer, Rejected, Withdrawn), dates, and details of the resume you sent |
| `application_resumes` | The resume file you sent for each application, compressed |
| `meta`, `agent_runs` | The agent's latest run and a 30-day history of runs, shown at the top of the website |

How things behave:

- **Scores are saved per resume version.** Each score is stored under a fingerprint of the resume's text. If you
  replace a master resume, its jobs are scored again over the next few runs, and the old scores stop counting.
- **Jobs that disappear from a careers site** (usually filled) are marked "no longer listed" and hidden by default.
- **Discarded jobs stay discarded.** The agent keeps them in the database, so they never come back as new.
- **Resume files are compressed without losing anything** before they're stored: PDFs have their internal data
  repacked, Word files are re-zipped at maximum compression, and everything is then zlib-compressed. Downloads
  give you the original file back. Typical PDF resumes shrink only about 5%, because they're already compressed
  inside; text-heavy Word files shrink more. The website shows the real saving for each file.

### Set up the agent on your Mac

1. Add these to `.env` (see `.env.example`): `MONGODB_URI`, and your AI key (`LLM_API_KEY`, plus `LLM_BASE_URL` /
   `LLM_MODEL` if you don't use Groq).
2. Install the requirements: `pip install -r requirements-local.txt`.
3. Optional, once: copy the desktop version's history into the database with `.venv/bin/python import_local.py`.
   It copies `data/scan_history.json` and `data/applications.json`, and it's safe to run again.
4. Start the hourly schedule: `./scripts/install_agent.sh`. It runs once straight away and then every hour while
   your Mac is awake; a run missed during sleep happens when the Mac wakes. Its log is `logs/agent.log`.
   Stop it with `./scripts/uninstall_agent.sh`. Run it by hand any time with `.venv/bin/python agent.py`.

**How much AI it uses:** each run scores up to 15 new jobs per resume (about 10 requests for both resumes, more if
the AI pauses for rate limits). That's about 240 requests a day, well inside Groq's free 1,000 a day. Each master
resume is read by the AI only once, until you replace it.

### Put the website on Vercel

1. Push this folder to a GitHub repository. `.env`, `data/` and `logs/` are git-ignored, so your keys and personal
   files stay on your computer.
2. In Vercel, choose **Add New > Project**, import the repository, and keep the default settings.
   `vercel.json` already sets everything up.
3. Before deploying, open **Environment Variables** and add:

   | Name | Value |
   |---|---|
   | `APP_PASSWORD` | Your sign-in password, **at least 12 characters** (the same one as in `.env`). |
   | `MONGODB_URI` | Your MongoDB connection string. |
   | `MONGODB_DB` | Optional, default `job_search_helper`. |
   | `LLM_API_KEY` | Your AI key, only needed for cover letters on the website. |
   | `LLM_BASE_URL`, `LLM_MODEL` | Only if you don't use Groq's defaults. |
   | `SESSION_SECRET` | Optional. Any long random text. Changing it signs out every browser. |

4. In MongoDB Atlas, open **Network Access** and allow connections from anywhere (`0.0.0.0/0`). Vercel's servers
   don't have fixed addresses, so a narrower list would block them. Your database user's password still protects
   the data, so use a strong one.
5. Click **Deploy**, open the link, and sign in. Upload your two master resumes on the **Master resumes** tab;
   jobs appear after the agent's next run (or straight away for imported jobs, if one of them is `data/resume.pdf`).

If you change an environment variable later, redeploy so it takes effect. Changing `APP_PASSWORD` signs you out
everywhere. The website accepts resume files up to 4 MB (Vercel's upload limit).

**Try the website on your computer first (optional):** install the [Vercel CLI](https://vercel.com/docs/cli)
(`npm i -g vercel`) and run `vercel dev`.

## Tests

```bash
python -m pytest -q
```

The tests use fake job boards and a fake AI provider, so they need no keys and cost nothing.
# job-search-helper
