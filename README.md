# Job Search Helper

Upload your resume and get a ranked list of matching jobs in **Houston, TX** (and optionally **remote US**),
with an explanation of why you fit, what's missing, and a tailored cover letter for any job you choose.

It runs on your own computer, in your web browser, or as a password-protected website on Vercel (see below). All AI features use **one API key** for any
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

## Put it online with Vercel

The web version lives in `api/` (a small Python server) and `public/` (the page). It reuses the same
`jobhelper/` code, so search, scoring and cover letters work the same way as on your computer.

**What's different online**

- **A password protects it.** Anyone who opens the link sees only a sign-in box.
- **Your data is saved in MongoDB**, so it's the same on every device you sign in from:

  | Collection | What's in it |
  |---|---|
  | `resumes` | Your resume file (download it again with "Download saved resume") and the text read from it |
  | `profiles` | What the AI read from your resume, and your search keywords |
  | `jobs` | Every job a search finds (one per job, updated on each search), with its AI score and cover letter |
  | `applications` | Jobs you applied to and their status |
  | `meta` | Which jobs your latest search scored, so the page shows them again |

  Uploading a new resume replaces the old one. "Delete saved resume" removes the resume and profile but keeps your
  jobs and applications. Import on the "My applications" tab accepts `data/applications.json` from the desktop version.
- **There's no "Hourly matches" tab.** The hourly scan (`scan.py`) still runs on your computer with the desktop app.
- **Resumes can be up to 4 MB** (Vercel's upload limit), which is plenty for any resume.

**Deploy (about 5 minutes)**

1. Push this folder to a GitHub repository. `.env` and `data/` are git-ignored, so your key and personal files
   stay on your computer.
2. In Vercel, choose **Add New > Project**, import the repository, and keep the default settings.
   `vercel.json` already sets everything up.
3. Before deploying, open **Environment Variables** and add:

   | Name | Value |
   |---|---|
   | `APP_PASSWORD` | Your sign-in password, **at least 12 characters**. A long passphrase is best. |
   | `MONGODB_URI` | Your MongoDB connection string (`mongodb+srv://user:password@cluster.../`). |
   | `MONGODB_DB` | Optional, default `job_search_helper`. |
   | `LLM_API_KEY` | Your AI key (same as in `.env`). |
   | `LLM_BASE_URL`, `LLM_MODEL` | Only if you don't use Groq's defaults. |
   | `LLM_BATCH_SIZE` | Optional, default 3. |
   | `SESSION_SECRET` | Optional. Any long random text. Changing it signs out every browser. |

4. In MongoDB Atlas, open **Network Access** and allow connections from anywhere (`0.0.0.0/0`). Vercel's servers
   don't have fixed addresses, so a narrower list would block them. Your database user's password still protects it,
   so use a strong one.
5. Click **Deploy**, open the link, and sign in.

If you change an environment variable later, redeploy so it takes effect. Changing `APP_PASSWORD` signs you out
everywhere. Ollama doesn't work online, because Vercel can't reach your computer.

**Try the web version on your computer first (optional):** install the [Vercel CLI](https://vercel.com/docs/cli) (`npm i -g vercel`),
add `APP_PASSWORD` to your `.env`, and run `vercel dev`.

**How it stays within Vercel's time limits:** the job-board search runs as 6 short requests in parallel, and the
AI scores a few jobs per request. Each request is allowed up to 300 seconds (`maxDuration` in `vercel.json`),
which is the limit on Vercel's free Hobby plan with its default settings.

## Tests

```bash
python -m pytest -q
```

The tests use fake job boards and a fake AI provider, so they need no keys and cost nothing.
