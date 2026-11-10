// Job Search Helper: browser side of the Vercel version.
// Your data (resume, profile, jobs found, scores, cover letters, applications) is saved in MongoDB by the
// server, so it's the same on every device. Only the page settings (sliders etc.) are kept in this browser.
"use strict";

const $ = (id) => document.getElementById(id);
const STATUSES = ["Applied", "Interview", "Offer", "Rejected", "Withdrawn"];
const SETTINGS_KEY = "jsh.settings.v1";
const OLD_KEYS = { state: "jsh.state.v1", apps: "jsh.applications.v1" }; // browser-only storage, before MongoDB

let server = {};   // from /api/status
let state = {};    // from /api/data: resume, profile, keywords, last_search, jobs{}, scores{}, letters{}, applications{}

// ---- browser storage (settings only; may be unavailable in private windows) -------------------

function load(key, fallback) {
  try { const v = localStorage.getItem(key); return v ? JSON.parse(v) : fallback; } catch { return fallback; }
}
function save(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* fine for this visit */ }
}
function forget(key) {
  try { localStorage.removeItem(key); } catch { /* nothing to do */ }
}

// ---- small DOM helpers (text only: job postings are untrusted) --------------------------------

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === undefined || c === null || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function safeUrl(u) {
  try { const url = new URL(u); return url.protocol === "https:" || url.protocol === "http:" ? url.href : null; }
  catch { return null; }
}

function show(node, message) {
  node.textContent = message || "";
  node.hidden = !message;
}

const today = () => new Date().toLocaleDateString("en-CA"); // YYYY-MM-DD in local time

// ---- API -------------------------------------------------------------------------------------

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

async function api(path, { body, raw, method = "POST" } = {}) {
  const opts = { method, credentials: "same-origin", headers: {} };
  if (raw) { opts.body = raw; opts.headers["Content-Type"] = "application/octet-stream"; }
  else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  let resp;
  try { resp = await fetch(path, opts); }
  catch { throw new ApiError("Could not reach the server. Check your internet connection.", 0); }
  let data = null;
  try { data = await resp.json(); } catch { /* e.g. a platform timeout page */ }
  if (resp.status === 401 && path !== "/api/login") { showLogin(); }
  if (!resp.ok) {
    const fallback = resp.status === 504 ? "The server took too long to answer. Please try again."
      : resp.status === 413 ? "That upload is too large." : `Server error (${resp.status}). Please try again.`;
    throw new ApiError((data && data.error) || fallback, resp.status);
  }
  return data;
}

// ---- views -----------------------------------------------------------------------------------

function showOnly(view) {
  for (const id of ["login-view", "setup-view", "app-view"]) $(id).hidden = id !== view;
}
function showLogin() {
  showOnly("login-view");
  $("password").focus();
}
function showSetup(message) {
  showOnly("setup-view");
  show($("setup-error"), message);
}

async function boot() {
  try { server = await api("/api/status", { method: "GET" }); }
  catch (e) { showSetup(e.message); return; }
  if (server.password_problem) { showSetup(server.password_problem); return; }
  if (!server.logged_in) { showLogin(); return; }
  if (server.db_problem) { showSetup(server.db_problem); return; }
  try { state = await api("/api/data", { method: "GET" }); }
  catch (e) { if (e.status !== 401) showSetup(e.message); return; }
  startApp();
  migrateOldBrowserData();
}

function startApp() {
  showOnly("app-view");
  const ai = $("ai-status");
  if (server.ai_problem) { ai.textContent = "AI not set up"; ai.title = server.ai_problem; ai.classList.add("bad"); }
  else { ai.textContent = "AI: " + server.ai_model; ai.classList.remove("bad"); }
  const s = load(SETTINGS_KEY, {});
  if (s.roles) $("roles").value = s.roles;
  if (s.include_remote === false) $("include-remote").checked = false;
  if (s.max_jobs) $("max-jobs").value = s.max_jobs;
  if (s.min_score !== undefined) $("min-score").value = s.min_score;
  syncSettings();
  renderAll();
}

function renderAll() { renderResume(); renderProfile(); renderResults(); renderApps(); }

// Applications saved in this browser by the earlier browser-only version move to the database once.
async function migrateOldBrowserData() {
  const old = load(OLD_KEYS.apps, null);
  forget(OLD_KEYS.state); // resume/results from the old version: the database is the source now
  if (!old || typeof old !== "object" || !Object.keys(old).length) { forget(OLD_KEYS.apps); return; }
  try {
    const out = await api("/api/applications", { body: { action: "import", applications: old } });
    state.applications = out.applications;
    forget(OLD_KEYS.apps);
    renderApps(); renderResults();
    $("apps-msg").textContent = `Moved ${out.imported} application${out.imported === 1 ? "" : "s"} from this browser to your database.`;
  } catch { /* keep them in the browser and try again next visit */ }
}

// ---- settings --------------------------------------------------------------------------------

function settings() {
  return {
    roles: $("roles").value,
    include_remote: $("include-remote").checked,
    max_jobs: Number($("max-jobs").value),
    min_score: Number($("min-score").value),
  };
}
function syncSettings() {
  const s = settings();
  $("max-jobs-out").textContent = s.max_jobs;
  $("min-score-out").textContent = s.min_score;
  const b = server.batch_size || 3;
  $("max-jobs-help").textContent = `Free AI tiers limit requests per minute and per day. Scoring ${b} jobs per `
    + `request, ${s.max_jobs} jobs uses about ${Math.ceil(s.max_jobs / b)} requests.`;
  save(SETTINGS_KEY, s);
}

// ---- step 1: resume --------------------------------------------------------------------------

function renderResume() {
  const r = state.resume;
  $("analyze").disabled = !r || Boolean(server.ai_problem);
  $("forget").hidden = !r;
  $("download-resume").hidden = !r;
  $("resume-status").textContent = r ? `Saved: ${r.name} (uploaded ${String(r.uploaded_at || "").slice(0, 10)})` : "";
  if (server.ai_problem) show($("resume-error"), server.ai_problem);
}

async function reload() {
  state = await api("/api/data", { method: "GET" });
  renderAll();
}

async function onFile() {
  const file = $("resume-file").files[0];
  show($("resume-error"), "");
  if (!file) return;
  if (file.size > 4 * 1024 * 1024) { show($("resume-error"), "That file is larger than 4 MB. Please upload a smaller resume file."); return; }
  $("resume-status").textContent = "Reading and saving...";
  try {
    await api("/api/resume?name=" + encodeURIComponent(file.name), { raw: file });
    $("resume-file").value = "";
    await reload();
  } catch (e) {
    show($("resume-error"), e.message);
    renderResume();
  }
}

async function onAnalyze() {
  const btn = $("analyze");
  btn.disabled = true; btn.textContent = "Reading your resume...";
  show($("resume-error"), "");
  try {
    const out = await api("/api/analyze", { body: { roles: settings().roles } });
    state.profile = out.profile;
    state.keywords = out.keywords;
    renderProfile();
  } catch (e) {
    show($("resume-error"), e.message);
  } finally {
    btn.textContent = "Analyze my resume";
    renderResume();
  }
}

async function onForget() {
  if (!confirm("Delete your saved resume and profile from the database? Your applications and saved jobs stay.")) return;
  try {
    await api("/api/resume/forget");
    await reload();
  } catch (e) {
    show($("resume-error"), e.message);
  }
}

// ---- step 2: profile + search ----------------------------------------------------------------

function renderProfile() {
  const p = state.profile;
  $("profile-card").hidden = !p;
  if (!p) return;
  $("p-name").textContent = p.name || "Candidate";
  $("p-headline").textContent = p.headline;
  $("p-summary").textContent = p.summary;
  $("p-strengths").textContent = (p.strengths || []).join("; ");
  $("p-years").textContent = `${p.years_experience} yrs`;
  $("p-seniority").textContent = String(p.seniority || "").replace(/_/g, " ");
  $("p-skills").textContent = (p.skills || []).slice(0, 25).join(", ");
  $("keywords").value = (state.keywords || []).join(", ");
}

function compareOrder(a, b) { // larger tuple first, like Python's sort(reverse=True)
  const x = a.order || [], y = b.order || [];
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    if ((y[i] || 0) !== (x[i] || 0)) return (y[i] || 0) - (x[i] || 0);
  }
  return 0;
}

function dedupe(jobs) { // same title at the same company in several cities: keep the fuller description
  const seen = new Map();
  for (const j of jobs) {
    const key = j.company.toLowerCase().trim() + "\u0000" + j.title.toLowerCase().trim();
    const prev = seen.get(key);
    if (!prev || (j.dlen || 0) > (prev.dlen || 0)) seen.set(key, j);
  }
  return [...seen.values()];
}

function progress(value, text) {
  $("progress-wrap").hidden = false;
  $("progress").value = Math.min(1, value);
  $("progress-text").textContent = text;
}

const STOP_WORDS = ["API key", "today's free", "not found", "connect", "AI not set up", "sign in", "database"];

async function onFind() {
  const btn = $("find");
  const s = settings();
  const keywords = $("keywords").value.split(",").map((k) => k.trim()).filter(Boolean);
  btn.disabled = true;
  show($("search-error"), "");
  const notes = [];
  try {
    // 1. Search the job boards, in parallel slices. The server saves every job it finds.
    const parts = server.search_parts || 1;
    let done = 0, found = [];
    progress(0.02, "Searching about 180 company job boards plus Hacker News startup posts (about a minute)...");
    const results = await Promise.allSettled([...Array(parts).keys()].map(async (part) => {
      const out = await api("/api/search", { body: { part, keywords, include_remote: s.include_remote } });
      done += 1;
      found = found.concat(out.jobs);
      progress(0.5 * done / parts, `Searched ${done} of ${parts} groups of job boards (${found.length} matching jobs so far)...`);
    }));
    const failed = results.filter((r) => r.status === "rejected");
    if (failed.length === parts) throw failed[0].reason;
    if (failed.length) notes.push(`${failed.length} of ${parts} groups of job boards didn't answer, so some jobs may be missing.`);
    found = dedupe(found).sort(compareOrder);
    if (!found.length) {
      $("progress-wrap").hidden = true;
      show($("search-error"), "No matching jobs found. Try adding more job titles, or turn on remote jobs.");
      return;
    }

    // 2. Remember this search, then have the AI score the most promising jobs, a few per request.
    const ids = found.slice(0, Math.min(s.max_jobs, server.max_jobs_per_search || 60)).map((j) => j.id);
    const saved = await api("/api/searches", { body: {
      job_ids: ids, keywords, include_remote: s.include_remote, total_found: found.length } });
    state.keywords = keywords;
    state.jobs = saved.jobs;
    state.scores = {};
    state.letters = {};
    state.last_search = { total_found: found.length, keywords, include_remote: s.include_remote };
    const batch = server.batch_size || 3;
    const errors = [];
    for (let i = 0; i < ids.length; i += batch) {
      progress(0.5 + 0.5 * i / ids.length,
        `Found ${found.length} jobs. The AI is scoring the top ${ids.length} (${i} done; free tiers may pause briefly)...`);
      try {
        const out = await api("/api/score", { body: { job_ids: ids.slice(i, i + batch) } });
        Object.assign(state.scores, out.scores);
        renderResults();
      } catch (e) {
        errors.push(e.message);
        if (e.status === 401 || STOP_WORDS.some((w) => e.message.includes(w))) break;
      }
    }
    $("progress-wrap").hidden = true;
    if (!Object.keys(state.scores).length) throw new Error(errors[0] || "The AI could not score any jobs.");
    if (errors.length) notes.unshift(`Some jobs couldn't be scored: ${errors[0]}`);
    show($("search-error"), notes.join(" "));
  } catch (e) {
    $("progress-wrap").hidden = true;
    show($("search-error"), e.message);
  } finally {
    btn.disabled = false;
    renderResults();
  }
}

// ---- step 3: results -------------------------------------------------------------------------

function scoreClass(n) { return n >= 80 ? "s-good" : n >= 60 ? "s-ok" : "s-weak"; }
function bullets(items) { return el("ul", {}, (items || []).map((x) => el("li", {}, x))); }

function applyLink(job) {
  const href = safeUrl(job.apply_url) || safeUrl(job.url);
  return href ? el("a", { class: "button primary-link", href, target: "_blank", rel: "noopener noreferrer" }, "Open & apply ↗")
    : el("span", { class: "muted" }, "No valid link");
}

function renderResults() {
  const card = $("results-card");
  const scores = state.scores || {};
  const jobs = state.jobs || {};
  const ranked = Object.values(scores).filter((s) => jobs[s.job_id]).sort((a, b) => b.score - a.score);
  card.hidden = !ranked.length;
  if (!ranked.length) return;
  const minScore = settings().min_score;
  const shown = ranked.filter((s) => s.score >= minScore);
  const apps = state.applications || {};
  const last = state.last_search || {};
  $("results-title").textContent = `3. Your best matches (${shown.length} shown)`;
  $("results-caption").textContent = `Found ${last.total_found || ranked.length} relevant openings`
    + (last.searched_at ? ` on ${String(last.searched_at).slice(0, 10)}` : "")
    + `; the AI scored the ${Object.keys(jobs).length} that best match your skills. `
    + `${state.saved_jobs ? `${state.saved_jobs} jobs are saved in your database so far. ` : ""}`
    + `Lower "Hide jobs scoring below" in Settings to see more, or raise "How many jobs" and search again.`;

  const list = $("results");
  const open = new Set([...list.querySelectorAll("details[open]")].map((d) => d.dataset.id));
  list.replaceChildren(...shown.map((s) => {
    const j = jobs[s.job_id];
    const done = Boolean(apps[j.id]);
    const letterBox = el("div");
    const letterBtn = el("button", { onclick: () => writeLetter(j, letterBox, letterBtn) }, "Write cover letter");
    const applyBtn = done ? el("span", { class: "applied" }, `Status: ${apps[j.id].status}`)
      : el("button", { onclick: (e) => markApplied(j, e.target) }, "I applied ✓");
    if (state.letters && state.letters[j.id]) showLetter(letterBox, state.letters[j.id]);
    return el("details", { class: "job", "data-id": j.id, open: open.has(j.id) },
      el("summary", {},
        el("span", { class: "score " + scoreClass(s.score) }, s.score),
        el("span", { class: "job-title" }, j.title, " · ", j.company, " ", el("small", {}, "· " + j.location)),
        done ? el("span", { class: "applied" }, "✓ applied") : null),
      el("div", { class: "job-body" },
        el("p", {}, el("strong", {}, s.verdict), j.posted ? ` · posted ${j.posted}` : "",
          ` · via ${j.source}`, ` · H-1B: ${j.visa_label || "unknown"}`),
        (j.tags || []).length ? el("div", { class: "chips" }, j.tags.map((t) => el("span", { class: "chip" }, t))) : null,
        (s.matched_skills || []).length ? el("p", {}, el("strong", {}, "Your matching skills: "), s.matched_skills.join(", ")) : null,
        s.domain_match ? el("p", {}, el("strong", {}, "Domain fit: "), s.domain_match) : null,
        el("strong", {}, "Why you fit"), bullets(s.why),
        (s.gaps || []).length ? [el("strong", {}, "Gaps to address"), bullets(s.gaps)] : null,
        el("p", {}, el("strong", {}, "Resume tip: "), s.resume_tip),
        el("div", { class: "row" }, applyLink(j), letterBtn, applyBtn),
        letterBox));
  }));
}

async function writeLetter(job, box, btn) {
  btn.disabled = true; btn.textContent = "Writing...";
  try {
    const out = await api("/api/cover-letter", { body: { job_id: job.id } });
    state.letters = state.letters || {};
    state.letters[job.id] = out.letter;
    showLetter(box, out.letter);
  } catch (e) {
    box.replaceChildren(el("p", { class: "error" }, e.message));
  } finally {
    btn.disabled = false; btn.textContent = "Write cover letter";
  }
}

function showLetter(box, text) {
  const area = el("textarea", { "aria-label": "Cover letter" });
  area.value = text;
  const copy = el("button", { class: "ghost", onclick: async () => {
    try { await navigator.clipboard.writeText(area.value); copy.textContent = "Copied ✓"; }
    catch { area.select(); copy.textContent = "Press Ctrl/Cmd+C to copy"; }
  } }, "Copy");
  box.replaceChildren(el("label", {}, "Cover letter (review and edit before sending)", area),
    el("p", { class: "muted" }, "The AI's draft is saved. Edits you make here aren't, so copy it when you're done."),
    el("div", { class: "row" }, copy));
}

function csvCell(v) { const s = String(v ?? ""); return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; }

function downloadCsv() {
  const rows = [["score", "verdict", "title", "company", "location", "apply_url", "why", "gaps"]];
  const ranked = Object.values(state.scores || {}).sort((a, b) => b.score - a.score);
  for (const s of ranked) {
    const j = (state.jobs || {})[s.job_id];
    if (j) rows.push([s.score, s.verdict, j.title, j.company, j.location, j.apply_url, (s.why || []).join(" | "), (s.gaps || []).join(" | ")]);
  }
  // Leading "=", "+", "-", "@" would run as formulas in Excel; prefix them so they show as text.
  const text = rows.map((r) => r.map((v) => csvCell(/^[=+\-@]/.test(String(v)) ? "'" + v : v)).join(",")).join("\r\n");
  download("job_matches.csv", "﻿" + text, "text/csv");
}

function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = el("a", { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---- applications ----------------------------------------------------------------------------

async function changeApps(body) {
  const out = await api("/api/applications", { body });
  state.applications = out.applications;
  renderApps(); renderResults();
  return out;
}

async function markApplied(job, btn) {
  btn.disabled = true;
  try { await changeApps({ action: "mark", job_id: job.id }); }
  catch (e) { btn.disabled = false; btn.textContent = e.message; }
}

function renderApps() {
  const apps = state.applications || {};
  const entries = Object.entries(apps).sort((a, b) => String(b[1].applied_on || "").localeCompare(String(a[1].applied_on || "")));
  $("apps-count").textContent = entries.length ? `(${entries.length})` : "";
  if (!entries.length) {
    $("apps").replaceChildren(el("p", { class: "muted" }, "Jobs you mark as applied will show up here so you can track interviews and follow-ups."));
    return;
  }
  $("apps").replaceChildren(...entries.map(([id, a]) => {
    const href = safeUrl(a.url);
    const select = el("select", { "aria-label": `Status for ${a.title}`, onchange: async (e) => {
      try { await changeApps({ action: "status", job_id: id, status: e.target.value }); }
      catch (err) { $("apps-msg").textContent = err.message; renderApps(); }
    } }, STATUSES.map((s) => el("option", { value: s, selected: s === a.status }, s)));
    return el("div", { class: "app-row" },
      el("div", {}, el("strong", {}, a.title), " at ", a.company, el("br"),
        el("span", { class: "muted" }, [a.location, a.applied_on ? `applied ${a.applied_on}` : ""].filter(Boolean).join(" · "),
          href ? [" · ", el("a", { href, target: "_blank", rel: "noopener noreferrer" }, "posting")] : null)),
      select,
      el("button", { class: "ghost", onclick: async () => {
        if (!confirm(`Remove "${a.title}" at ${a.company} from your applications?`)) return;
        try { await changeApps({ action: "remove", job_id: id }); }
        catch (err) { $("apps-msg").textContent = err.message; }
      } }, "Remove"));
  }));
}

async function onImport(e) {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  let data;
  try {
    data = JSON.parse(await file.text());
    if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error();
  } catch {
    $("apps-msg").textContent = "That file couldn't be read. Choose an applications JSON file exported from this app.";
    return;
  }
  try {
    const out = await changeApps({ action: "import", applications: data });
    $("apps-msg").textContent = `Imported ${out.imported} application${out.imported === 1 ? "" : "s"}.`;
  } catch (err) {
    $("apps-msg").textContent = err.message;
  }
}

// ---- wiring ----------------------------------------------------------------------------------

function selectTab(which) {
  const search = which === "search";
  $("tab-search").setAttribute("aria-selected", String(search));
  $("tab-apps").setAttribute("aria-selected", String(!search));
  $("panel-search").hidden = !search;
  $("panel-apps").hidden = search;
}

document.addEventListener("DOMContentLoaded", () => {
  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.submitter || $("login-form").querySelector("button");
    btn.disabled = true;
    show($("login-error"), "");
    try {
      await api("/api/login", { body: { password: $("password").value } });
      $("password").value = "";
      await boot();
    } catch (err) {
      show($("login-error"), err.message);
    } finally {
      btn.disabled = false;
    }
  });
  $("logout").addEventListener("click", async () => {
    try { await api("/api/logout"); } catch { /* signed out locally anyway */ }
    state = {};
    showLogin();
  });
  $("tab-search").addEventListener("click", () => selectTab("search"));
  $("tab-apps").addEventListener("click", () => selectTab("apps"));
  for (const id of ["roles", "include-remote", "max-jobs"]) $(id).addEventListener("input", syncSettings);
  $("min-score").addEventListener("input", () => { syncSettings(); renderResults(); });
  $("resume-file").addEventListener("change", onFile);
  $("analyze").addEventListener("click", onAnalyze);
  $("forget").addEventListener("click", onForget);
  $("find").addEventListener("click", onFind);
  $("csv").addEventListener("click", downloadCsv);
  $("export").addEventListener("click", () => download(`applications-${today()}.json`, JSON.stringify(state.applications || {}, null, 2), "application/json"));
  $("import").addEventListener("change", onImport);
  boot();
});
