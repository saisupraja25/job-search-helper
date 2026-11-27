// Job Search Helper: the website. The scheduled agent finds and scores jobs and saves them to
// MongoDB; this page shows them and saves what you do (applied, discarded, statuses, resumes) to the same
// database. Only the filter settings are kept in this browser.
"use strict";

const $ = (id) => document.getElementById(id);
const STATUSES = ["Applied", "Interview", "Offer", "Rejected", "Withdrawn"];
const FILTERS_KEY = "jsh.filters.v2";
const OLD_KEYS = ["jsh.state.v1", "jsh.applications.v1", "jsh.settings.v1"];

let server = {};      // /api/status
let info = {};        // /api/data: masters, last_run, last_searched, counts, applications
const lists = { new: { jobs: [], total: 0 }, discarded: { jobs: [], total: 0 } };
const picked = {};    // job id -> resume slot whose details are shown
let tab = "jobs";
let settingsLoaded = false;

// ---- helpers ---------------------------------------------------------------------------------

function load(key, fallback) {
  try { const v = localStorage.getItem(key); return v ? JSON.parse(v) : fallback; } catch { return fallback; }
}
function save(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* fine for this visit */ }
}

// Builds elements from text only: job postings are untrusted, so nothing is parsed as HTML.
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
function show(node, message) { node.textContent = message || ""; node.hidden = !message; }
function kb(n) { return n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round((n || 0) / 1024))} KB`; }
function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}
const today = () => new Date().toLocaleDateString("en-CA");
const qs = (o) => new URLSearchParams(o).toString();

// ---- API -------------------------------------------------------------------------------------

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

async function api(path, { body, raw, method } = {}) {
  const opts = { method: method || (body !== undefined || raw ? "POST" : "GET"), credentials: "same-origin", headers: {} };
  if (raw) { opts.body = raw; opts.headers["Content-Type"] = "application/octet-stream"; }
  else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  let resp;
  try { resp = await fetch(path, opts); }
  catch { throw new ApiError("Could not reach the server. Check your internet connection.", 0); }
  let data = null;
  try { data = await resp.json(); } catch { /* e.g. a platform timeout page */ }
  if (resp.status === 401 && path !== "/api/login") showLogin();
  if (!resp.ok) {
    const fallback = resp.status === 504 ? "The server took too long to answer. Please try again."
      : resp.status === 413 ? "That upload is too large." : `Server error (${resp.status}). Please try again.`;
    throw new ApiError((data && data.error) || fallback, resp.status);
  }
  return data;
}

// ---- views -----------------------------------------------------------------------------------

function showOnly(view) { for (const id of ["login-view", "setup-view", "app-view"]) $(id).hidden = id !== view; }
function showLogin() { showOnly("login-view"); $("password").focus(); }
function showSetup(message) { showOnly("setup-view"); show($("setup-error"), message); }

async function boot() {
  try { server = await api("/api/status"); } catch (e) { showSetup(e.message); return; }
  if (server.password_problem) { showSetup(server.password_problem); return; }
  if (!server.logged_in) { showLogin(); return; }
  if (server.db_problem) { showSetup(server.db_problem); return; }
  for (const k of OLD_KEYS) { try { localStorage.removeItem(k); } catch { /* none */ } }
  showOnly("app-view");
  restoreFilters();
  try { await refreshInfo(); } catch (e) { if (e.status !== 401) showSetup(e.message); return; }
  await loadJobs("new");
}

async function refreshInfo() {
  info = await api("/api/data");
  renderHeader();
  renderSearchSettings();
  renderMasters();
  renderApps();
  await refreshNotifications();
}

function selectTab(name) {
  tab = name;
  for (const b of document.querySelectorAll(".tabs button")) b.setAttribute("aria-selected", String(b.dataset.tab === name));
  for (const t of ["jobs", "applied", "discarded", "masters"]) $("panel-" + t).hidden = t !== name;
  if (name === "discarded") loadJobs("discarded");
  if (name === "jobs") loadJobs("new");
  if (name === "applied") renderApps();
}

// ---- header: counts and the agent's last run ---------------------------------------------------

function renderHeader() {
  const c = info.counts || {};
  $("count-new").textContent = c.new ? `(${c.new})` : "";
  $("count-applied").textContent = Object.keys(info.applications || {}).length ? `(${Object.keys(info.applications).length})` : "";
  $("count-discarded").textContent = c.discarded ? `(${c.discarded})` : "";
  const run = info.last_run;
  const pill = $("agent-pill");
  pill.classList.toggle("bad", Boolean(run && (run.failed || (run.errors || []).length)));
  pill.textContent = run ? `Last scan ${when(run.finished_at || run.started_at)}` : "Scheduled scan hasn't run yet";
  $("no-masters").hidden = (info.masters || []).length > 0;

  const card = $("agent-card");
  if (!run) {
    card.hidden = false;
    card.replaceChildren(el("p", {}, el("strong", {}, "The scheduled scan hasn't run yet. "),
      "The scheduled scan runs daily at 8:00 AM America/Chicago via GitHub Actions."));
    return;
  }
  const scored = Object.entries(run.scored || {}).map(([slot, n]) => `${n} for ${masterLabel(slot)}`).join(", ");
  const lines = [];
  if (run.failed) lines.push(el("p", { class: "error" }, "The last run failed: ", (run.errors || [])[0] || "unknown error"));
  else {
    lines.push(el("p", {}, el("strong", {}, `Last scan ${when(run.finished_at)}: `),
      `${run.found || 0} matching jobs listed, ${run.new_jobs || 0} new`, scored ? `, scored ${scored}` : "", "."));
    if (c.unscored) lines.push(el("p", { class: "muted" }, `${c.unscored} jobs are waiting to be scored; the agent scores more every hour.`));
    for (const e of run.errors || []) lines.push(el("p", { class: "warn" }, e));
  }
  card.hidden = false;
  card.replaceChildren(...lines);
}

function renderSearchSettings() {
  if (settingsLoaded) return;
  const settings = info.search_settings || {};
  $("scan-locations").value = (settings.locations || []).join("\n");
  settingsLoaded = true;
}

async function saveSearchSettings() {
  const button = $("save-search-settings");
  const message = $("search-settings-msg");
  button.disabled = true;
  message.textContent = "Saving...";
  try {
    const locations = $("scan-locations").value.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
    info.search_settings = await api("/api/search-settings", { body: { locations } });
    settingsLoaded = true;
    message.textContent = "Saved. The next scheduled scan will use these locations.";
    await loadJobs("new");
    await refreshNotifications();
  } catch (e) {
    message.textContent = e.message;
  } finally {
    button.disabled = false;
  }
}

async function refreshNotifications() {
  const card = $("new-alerts");
  if (!card) return;
  try {
    const out = await api("/api/notifications");
    if (!out.total) {
      card.hidden = true;
      card.replaceChildren();
      return;
    }
    const jobs = out.jobs || [];
    card.hidden = false;
    card.replaceChildren(
      el("strong", {}, `${out.total} new strong match${out.total === 1 ? "" : "es"} since the last scan`),
      el("p", { class: "muted" }, "Fit score 70+ based on your uploaded resume. Review the posting before applying."),
      el("ul", {}, jobs.map((j) => {
        const href = safeUrl(j.apply_url) || safeUrl(j.url);
        const title = `${j.best.score} · ${j.title} at ${j.company}${j.location ? ` — ${j.location}` : ""}`;
        return el("li", {}, href
          ? el("a", { href, target: "_blank", rel: "noopener noreferrer" }, title)
          : title);
      }))
    );
  } catch (e) {
    card.hidden = false;
    card.replaceChildren(el("p", { class: "error" }, `Could not load dashboard alerts: ${e.message}`));
  }
}

function masterLabel(slot) {
  const m = (info.masters || []).find((x) => x.slot === slot);
  return m ? m.label : `resume ${slot}`;
}

// ---- jobs list -------------------------------------------------------------------------------

function filters() {
  const f = {
    min: Number($("f-min").value),
    q: $("f-q").value.trim(),
    posted_after: $("f-posted-after").value,
    posted_before: $("f-posted-before").value,
  };
  for (const box of document.querySelectorAll("[data-filter]")) f[box.dataset.filter] = box.checked;
  return f;
}
function restoreFilters() {
  const f = load(FILTERS_KEY, null);
  if (!f) return;
  if (typeof f.min === "number") $("f-min").value = f.min;
  if (typeof f.posted_after === "string") $("f-posted-after").value = f.posted_after;
  if (typeof f.posted_before === "string") $("f-posted-before").value = f.posted_before;
  for (const box of document.querySelectorAll("[data-filter]")) if (box.dataset.filter in f) box.checked = Boolean(f[box.dataset.filter]);
  $("f-min-out").textContent = $("f-min").value;
}

let loadSeq = 0;
async function loadJobs(state, more = false) {
  const list = lists[state];
  const f = filters();
  if (state === "new") save(FILTERS_KEY, { ...f, q: "" });
  const params = { state, skip: more ? list.jobs.length : 0 };
  if (state === "new") {
    params.min = f.min;
    if (f.posted_after) params.posted_after = f.posted_after;
    if (f.posted_before) params.posted_before = f.posted_before;
    if (f.q) params.q = f.q;
    for (const k of ["houston", "energy", "sponsors", "startups", "hide_closed"]) if (f[k]) params[k] = 1;
  }
  const seq = ++loadSeq;
  try {
    const out = await api("/api/jobs?" + qs(params));
    if (seq !== loadSeq && !more) return; // a newer filter change is already loading
    list.jobs = more ? list.jobs.concat(out.jobs) : out.jobs;
    list.total = out.total;
    show($("jobs-error"), "");
  } catch (e) {
    show($("jobs-error"), e.message);
  }
  if (state === "new") renderJobs(); else renderDiscarded();
}

function scoreClass(n) { return n >= 80 ? "s-good" : n >= 60 ? "s-ok" : "s-weak"; }
function bullets(items) { return el("ul", {}, (items || []).map((x) => el("li", {}, x))); }

function applyLink(job, label = "Open & apply ↗") {
  const href = safeUrl(job.apply_url) || safeUrl(job.url);
  return href ? el("a", { class: "button primary-link", href, target: "_blank", rel: "noopener noreferrer" }, label)
    : el("span", { class: "muted" }, "No valid link");
}

function renderJobs() {
  const { jobs, total } = lists.new;
  $("jobs-caption").textContent = (info.masters || []).length
    ? `${total} job${total === 1 ? "" : "s"} to review, best first. Ranked by fit with your better resume, then your preferences: `
      + `${(info.search_settings && info.search_settings.locations || []).join(", ") || "all locations"}, H-1B sponsorship, energy, AI/LLM and data roles.`
    : "";
  const open = new Set([...$("jobs-list").querySelectorAll("details[open]")].map((d) => d.dataset.id));
  $("jobs-list").replaceChildren(...jobs.map((j) => jobCard(j, open.has(j.id))));
  $("jobs-more").hidden = jobs.length >= total;
}

function jobCard(j, isOpen) {
  const best = j.best || {};
  const card = el("details", { class: "job", "data-id": j.id, open: isOpen });
  card.append(el("summary", {},
    el("span", { class: "score " + scoreClass(best.score || 0), title: "Best fit score" }, best.score ?? "–"),
    el("span", { class: "job-title" }, j.title, " · ", j.company, " ", el("small", {}, "· " + (j.location || "").slice(0, 70))),
    j.is_new ? el("span", { class: "badge new" }, "new") : null,
    j.closed ? el("span", { class: "badge closed" }, "no longer listed") : null));
  const body = el("div", { class: "job-body" });
  card.append(body);
  card.addEventListener("toggle", () => { if (card.open && !body.childElementCount) fillJobBody(j, body); });
  if (isOpen) fillJobBody(j, body);
  return card;
}

function fillJobBody(j, body) {
  const ranked = [...(j.by_resume || [])].sort((a, b) => b.score - a.score);
  const slot = picked[j.id] || (ranked[0] && ranked[0].slot);
  const s = ranked.find((x) => x.slot === slot) || ranked[0];
  const letterBox = el("div");

  const scoreButtons = el("div", { class: "resume-scores", role: "group", "aria-label": "Score for each resume" },
    ranked.map((r, i) => el("button", { "aria-pressed": String(r.slot === slot), onclick: () => {
      picked[j.id] = r.slot; body.replaceChildren(); fillJobBody(j, body);
    } }, i === 0 && ranked.length > 1 ? el("span", { class: "best" }, "★ ") : null,
      `${r.label}: `, el("strong", { class: scoreClass(r.score) }, r.score), ` ${r.verdict}`)));
  if (ranked.length < (info.masters || []).length) {
    scoreButtons.append(el("span", { class: "muted" }, "Other resume: not scored yet"));
  }

  const letterBtn = el("button", { onclick: () => writeLetter(j, s.slot, letterBox, letterBtn) }, `Cover letter (${s ? s.label : ""})`);
  const appliedBtn = el("button", { onclick: () => markApplied(j, body, appliedBtn) }, "Mark as applied ✓");
  const discardBtn = el("button", { class: "ghost", onclick: () => setStatus(j, "discarded", discardBtn) }, "Discard");

  body.append(
    scoreButtons,
    el("p", {}, el("strong", {}, "H-1B: "), j.visa_label || "unknown",
      j.extra && j.extra.h1b_history ? ` · employer had ${j.extra.h1b_history} H-1B petitions approved in FY2021-2023` : "",
      j.posted ? ` · posted ${j.posted}` : "", ` · via ${j.source}`, j.first_seen_at ? ` · found ${when(j.first_seen_at)}` : ""),
    (j.tags || []).length ? el("div", { class: "chips" }, j.tags.map((t) => el("span", { class: "chip" }, t))) : null,
    s ? [
      (s.matched_skills || []).length ? el("p", {}, el("strong", {}, "Your matching skills: "), s.matched_skills.join(", ")) : null,
      s.domain_match ? el("p", {}, el("strong", {}, "Domain fit: "), s.domain_match) : null,
      el("strong", {}, "Why you fit"), bullets(s.why),
      (s.gaps || []).length ? [el("strong", {}, "Gaps to address"), bullets(s.gaps)] : null,
      s.resume_tip ? el("p", {}, el("strong", {}, "Resume tip: "), s.resume_tip) : null,
    ] : el("p", { class: "muted" }, "Not scored yet."),
    el("div", { class: "row" }, applyLink(j), s ? letterBtn : null, appliedBtn, discardBtn),
    letterBox);
  if (s) loadSavedLetter(j, s.slot, letterBox);
}

async function loadSavedLetter(j, slot, box) {
  try {
    const out = await api("/api/cover-letter?" + qs({ job_id: j.id, slot }));
    if (out.letter && !box.childElementCount) showLetter(box, out.letter);
  } catch { /* no saved letter */ }
}

async function writeLetter(j, slot, box, btn) {
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = "Writing...";
  try {
    const out = await api("/api/cover-letter", { body: { job_id: j.id, slot } });
    showLetter(box, out.letter);
  } catch (e) {
    box.replaceChildren(el("p", { class: "error" }, e.message));
  } finally {
    btn.disabled = false; btn.textContent = label;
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

async function setStatus(j, status, btn) {
  if (btn) btn.disabled = true;
  try {
    await api("/api/jobs/status", { body: { job_id: j.id, status } });
    for (const key of ["new", "discarded"]) {
      const l = lists[key];
      const before = l.jobs.length;
      l.jobs = l.jobs.filter((x) => x.id !== j.id);
      if (l.jobs.length < before) l.total -= 1;
    }
    await refreshInfo();
    renderJobs(); renderDiscarded();
    return true;
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = e.message; }
    return false;
  }
}

async function markApplied(j, body, btn) {
  btn.disabled = true;
  try {
    await api("/api/jobs/status", { body: { job_id: j.id, status: "applied" } });
  } catch (e) { btn.disabled = false; btn.textContent = e.message; return; }
  // Ask for the resume used, right where they clicked; the job leaves the list when they're done.
  const finish = async () => {
    lists.new.jobs = lists.new.jobs.filter((x) => x.id !== j.id);
    lists.new.total -= 1;
    await refreshInfo();
    renderJobs();
  };
  const msg = el("p", { class: "muted" });
  const input = el("input", { type: "file", accept: ".pdf,.docx,.doc,.txt,.rtf,.odt", "aria-label": "Resume you applied with" });
  input.addEventListener("change", async () => {
    if (!input.files[0]) return;
    msg.textContent = "Compressing and saving...";
    try {
      const r = await uploadAppResume(j.id, input.files[0]);
      msg.textContent = `Saved ${r.name}: ${kb(r.original_size)} → ${kb(r.stored_size)} stored.`;
      setTimeout(finish, 1500);
    } catch (e) { msg.textContent = e.message; }
  });
  body.replaceChildren(el("div", { class: "applied-panel" },
    el("p", {}, el("strong", {}, `Marked as applied: ${j.title} at ${j.company}.`)),
    el("p", {}, "Upload the resume you sent for this job (optional, you can also add it later on the Applied tab):"),
    input, msg,
    el("div", { class: "row" }, el("button", { onclick: finish }, "Done"),
      el("button", { class: "ghost", onclick: async (e) => {
        e.target.disabled = true;
        try {
          await api("/api/jobs/status", { body: { job_id: j.id, status: "new" } });
          body.replaceChildren(); fillJobBody(j, body); await refreshInfo();
        } catch (err) { e.target.disabled = false; msg.textContent = err.message; }
      } }, "Undo"))));
}

// ---- discarded -------------------------------------------------------------------------------

function renderDiscarded() {
  const { jobs, total } = lists.discarded;
  if (!jobs.length) {
    $("discarded-list").replaceChildren(el("p", { class: "muted" }, "Nothing discarded."));
  } else {
    $("discarded-list").replaceChildren(...jobs.map((j) => el("div", { class: "disc-row" },
      el("div", {}, el("strong", {}, j.title), " at ", j.company, el("br"),
        el("span", { class: "muted" }, [j.location, j.best ? `fit ${j.best.score}` : "", j.status_at ? `discarded ${when(j.status_at)}` : ""]
          .filter(Boolean).join(" · "))),
      el("button", { onclick: (e) => setStatus(j, "new", e.target) }, "Restore"))));
  }
  $("discarded-more").hidden = jobs.length >= total;
}

// ---- applications ----------------------------------------------------------------------------

async function uploadAppResume(jobId, file) {
  if (file.size > 4 * 1024 * 1024) throw new Error("That file is larger than 4 MB.");
  const out = await api("/api/applications/resume?" + qs({ job_id: jobId, name: file.name }), { raw: file });
  return out.resume;
}

async function changeApps(body) {
  const out = await api("/api/applications", { body });
  info.applications = out.applications;
  renderApps(); renderHeader();
  return out;
}

function renderApps() {
  const apps = info.applications || {};
  const entries = Object.entries(apps).sort((a, b) => String(b[1].applied_on || "").localeCompare(String(a[1].applied_on || "")));
  if (!entries.length) {
    $("apps").replaceChildren(el("p", { class: "muted" }, "Jobs you mark as applied show up here, so you can track interviews and follow-ups."));
    return;
  }
  $("apps").replaceChildren(...entries.map(([id, a]) => {
    const href = safeUrl(a.url);
    const select = el("select", { "aria-label": `Status for ${a.title}`, onchange: async (e) => {
      try { await changeApps({ action: "status", job_id: id, status: e.target.value }); }
      catch (err) { $("apps-msg").textContent = err.message; renderApps(); }
    } }, STATUSES.map((s) => el("option", { value: s, selected: s === a.status }, s)));

    const msg = el("span", { class: "muted" });
    const fileInput = el("input", { type: "file", accept: ".pdf,.docx,.doc,.txt,.rtf,.odt", hidden: true });
    fileInput.addEventListener("change", async () => {
      if (!fileInput.files[0]) return;
      msg.textContent = "Compressing and saving...";
      try { await uploadAppResume(id, fileInput.files[0]); await refreshInfo(); }
      catch (e) { msg.textContent = e.message; }
    });
    const pick = el("label", { class: "button ghost" }, a.resume ? "Replace" : "Upload resume used", fileInput);
    const r = a.resume;
    const resumeLine = el("div", { class: "resume-line" },
      r ? [el("span", {}, "📎 ", r.name, el("span", { class: "muted" }, ` (${kb(r.original_size)} → ${kb(r.stored_size)} stored)`)),
        el("a", { class: "button ghost", href: "/api/applications/resume?" + qs({ job_id: id }) }, "Download"), pick,
        el("button", { class: "ghost", onclick: async () => {
          if (!confirm(`Delete the saved resume for ${a.title}?`)) return;
          try { await api("/api/applications/resume/delete", { body: { job_id: id } }); await refreshInfo(); }
          catch (e) { msg.textContent = e.message; }
        } }, "Delete")]
        : [el("span", { class: "muted" }, "No resume saved."), pick],
      msg);

    return el("div", { class: "app-row" },
      el("div", {}, el("strong", {}, a.title), " at ", a.company, el("br"),
        el("span", { class: "muted" }, [a.location, a.applied_on ? `applied ${a.applied_on}` : "", a.fit ? `fit ${a.fit}` : ""]
          .filter(Boolean).join(" · "),
          href ? [" · ", el("a", { href, target: "_blank", rel: "noopener noreferrer" }, "posting")] : null),
        resumeLine),
      select,
      el("button", { class: "ghost", onclick: async () => {
        if (!confirm(`Remove "${a.title}" at ${a.company} from your applications? It goes back to your job list, and its saved resume is deleted.`)) return;
        try { await changeApps({ action: "remove", job_id: id }); await refreshInfo(); }
        catch (err) { $("apps-msg").textContent = err.message; }
      } }, "Remove"));
  }));
}

function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = el("a", { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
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
    await refreshInfo();
  } catch (err) { $("apps-msg").textContent = err.message; }
}

// ---- master resumes --------------------------------------------------------------------------

function renderMasters() {
  const bySlot = Object.fromEntries((info.masters || []).map((m) => [m.slot, m]));
  $("masters").replaceChildren(...["1", "2"].map((slot) => {
    const m = bySlot[slot];
    const msg = el("p", { class: "muted", role: "status" });
    const label = el("input", { type: "text", value: m ? m.label : "", placeholder: slot === "1" ? "e.g. AI Engineer resume" : "e.g. Data Engineer resume",
      "aria-label": `Name for resume ${slot}` });
    const fileInput = el("input", { type: "file", accept: ".pdf,.docx,.txt", hidden: true });
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      if (!file) return;
      if (file.size > 4 * 1024 * 1024) { msg.textContent = "That file is larger than 4 MB."; return; }
      msg.textContent = "Reading and saving...";
      try {
        await api("/api/masters?" + qs({ slot, name: file.name, label: label.value.trim() || file.name.replace(/\.[^.]+$/, "") }), { raw: file });
        await refreshInfo();
        loadJobs("new");
      } catch (e) { msg.textContent = e.message; }
    });
    return el("div", { class: "card" },
      el("h2", {}, `Resume ${slot}`, m ? el("span", { class: m.analyzed ? "badge" : "badge closed" }, m.analyzed ? "read by the agent" : "waiting for the next agent run") : null),
      el("label", {}, "Name", label),
      m ? el("div", { class: "row" }, el("button", { class: "ghost", onclick: async () => {
        try { await api("/api/masters/label", { body: { slot, label: label.value } }); await refreshInfo(); }
        catch (e) { msg.textContent = e.message; }
      } }, "Save name")) : null,
      m ? [
        el("p", {}, "📄 ", m.name, el("span", { class: "muted" }, ` · ${kb(m.size)} (${kb(m.stored_size)} stored) · uploaded ${when(m.uploaded_at)}`)),
        m.headline ? el("p", {}, el("strong", {}, "Read as: "), m.headline) : null,
        (m.keywords || []).length ? el("p", { class: "skills" }, el("strong", {}, "Searches for: "), m.keywords.join(", ")) : null,
        (m.skills || []).length ? el("p", { class: "skills" }, el("strong", {}, "Skills: "), m.skills.join(", ")) : null,
      ] : el("p", { class: "muted" }, "No resume uploaded yet."),
      el("div", { class: "row" },
        el("label", { class: "button primary-link" }, m ? "Replace file" : "Upload resume", fileInput),
        m ? el("a", { class: "button ghost", href: "/api/masters/file?" + qs({ slot }) }, "Download") : null,
        m ? el("button", { class: "ghost danger", onclick: async () => {
          if (!confirm(`Delete resume ${slot} (${m.label})? Jobs keep their scores, but this resume's scores stop counting.`)) return;
          try { await api("/api/masters/delete", { body: { slot } }); await refreshInfo(); loadJobs("new"); }
          catch (e) { msg.textContent = e.message; }
        } }, "Delete") : null),
      msg);
  }));
}

// ---- wiring ----------------------------------------------------------------------------------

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
    try { await api("/api/logout", { body: {} }); } catch { /* signed out locally anyway */ }
    showLogin();
  });
  for (const b of document.querySelectorAll(".tabs button")) b.addEventListener("click", () => selectTab(b.dataset.tab));
  document.addEventListener("click", (e) => { const g = e.target.closest("[data-goto]"); if (g) selectTab(g.dataset.goto); });

  let timer;
  const reload = () => { clearTimeout(timer); timer = setTimeout(() => loadJobs("new"), 250); };
  $("f-q").addEventListener("input", reload);
  $("f-min").addEventListener("input", () => { $("f-min-out").textContent = $("f-min").value; reload(); });
  $("f-posted-after").addEventListener("change", reload);
  $("f-posted-before").addEventListener("change", reload);
  $("save-search-settings").addEventListener("click", saveSearchSettings);
  for (const box of document.querySelectorAll("[data-filter]")) box.addEventListener("change", reload);
  $("jobs-more").addEventListener("click", () => loadJobs("new", true));
  $("discarded-more").addEventListener("click", () => loadJobs("discarded", true));
  $("export").addEventListener("click", () => download(`applications-${today()}.json`, JSON.stringify(info.applications || {}, null, 2), "application/json"));
  $("import").addEventListener("change", onImport);

  // Refresh scan status and dashboard alerts while the page is open.
  setInterval(async () => {
    if (document.hidden || $("app-view").hidden) return;
    try { await refreshInfo(); if (tab === "jobs" && !$("jobs-list").querySelector("details[open]")) loadJobs("new"); }
    catch { /* try again next time */ }
  }, 5 * 60 * 1000);
  boot();
});
