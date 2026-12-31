"use strict";
// Minimal UI over the API to try the workflow. All text is inserted with textContent (no innerHTML of data).

const API = "/api/v1";
const PIPELINE = ["product_owner", "business_analyst", "ux_designer", "solution_architect", "qa_tester", "scrum_master"];
const AGENT_NAMES = {
  product_owner: "Product Owner", business_analyst: "Business Analyst", ux_designer: "UX Designer",
  solution_architect: "Solution Architect", qa_tester: "QA Engineer", scrum_master: "Scrum Master",
  api_designer: "API Designer", technical_writer: "Technical Writer", ui_prototyper: "UI Prototyper",
};
const state = { token: sessionStorage.getItem("token"), project: null, requirement: null, catalog: null, timers: [], view: 0,
                lang: localStorage.getItem("lang") || "en" };
// Every navigation bumps state.view; a render that finishes after the user moved on is dropped.
const newView = () => ++state.view;

// --- helpers ------------------------------------------------------------------------------------
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (let [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (["placeholder", "aria-label", "title"].includes(k)) v = T(v);
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) el.append(c instanceof Node ? c : T(String(c)));
  return el;
}
const $ = (sel, root = document) => root.querySelector(sel);

// The browser's append/prepend/replaceChildren/before/after print null and undefined as the text "null"/"undefined".
// Optional parts are written as `cond ? h(...) : null` everywhere, so empty ones are skipped here, as h() does.
for (const proto of [Element.prototype, DocumentFragment.prototype]) {
  for (const name of ["append", "prepend", "replaceChildren", "before", "after"]) {
    const native = proto[name];
    if (!native) continue;
    proto[name] = function (...nodes) { return native.apply(this, nodes.filter((n) => n !== null && n !== undefined && n !== false)); };
  }
}

async function api(path, { method = "GET", body, form, raw } = {}) {
  const headers = { Authorization: `Bearer ${state.token}` };
  let payload;
  if (form) payload = form;
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch(API + path, { method, headers, body: payload });
  if (res.status === 401) { logout(); throw new Error("Session expired"); }
  if (!res.ok) {
    let detail = res.statusText;
    try { const data = await res.json(); detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail); } catch {}
    throw new Error(detail);
  }
  if (raw) return res;
  if (res.status === 204) return null;  // done, nothing to read
  const type = res.headers.get("content-type") || "";
  return type.includes("json") ? res.json() : res.text();
}

async function download(path, fallbackName) {
  const res = await api(path, { raw: true });
  const disposition = res.headers.get("content-disposition") || "";
  const name = (disposition.match(/filename="?([^"]+)"?/) || [])[1] || fallbackName;
  const url = URL.createObjectURL(await res.blob());
  const a = h("a", { href: url, download: name });
  document.body.append(a); a.click(); a.remove(); URL.revokeObjectURL(url);
}

function clearTimers() { state.timers.forEach(clearTimeout); state.timers = []; state.stream?.abort(); state.stream = null; newView(); }
function poll(fn, ms = 1000) { const t = setTimeout(fn, ms); state.timers.push(t); }
function statusBadge(s) { return h("span", { class: `status ${s}` }, (s || "").replace(/_/g, " ")); }
function flash(target, message, ok = true) { target.textContent = message; target.className = ok ? "ok" : "error"; }

// "by Agent · model · simulated" badge; click shows the agent run's exact inputs and outputs.
function byBadge(info) {
  if (!info) return null;
  return h("button", { class: `by a-${info.agent_key}`, type: "button", title: `Produced by ${info.agent} using ${info.model}` +
      (info.skills.length ? `\nSkills: ${info.skills.join(", ")}` : "") + "\nClick to see its input and output",
    onclick: () => showAgentRun(info.agent_run_id) },
    h("span", { class: "dot", "aria-hidden": "true" }), info.agent, h("span", { class: "model" }, "· ", modelText(info.model)),
    info.simulated ? h("span", { class: "sim" }, "· simulated") : null);
}

// --- auth -----------------------------------------------------------------------------------------
function logout() {
  sessionStorage.removeItem("token"); state.token = null; clearTimers(); clearInterval(state.approvalTimer);
  state.me = null; state.access = null; state.project = null; state.requirement = null; state.currentView = null;
  state.roles = null; $("#account-link").hidden = true;
  $("#project-list").replaceChildren(); $("#project-view").replaceChildren();
  $("#app-view").hidden = true; $("#logout").hidden = true; $("#guide-link").hidden = true; $("#mode-badge").hidden = true; $("#login-view").hidden = false;
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const data = new URLSearchParams(new FormData(e.target));
  const res = await fetch(`${API}/auth/login`, { method: "POST", body: data });
  if (!res.ok) { flash($("#login-error"), T("Invalid username or password"), false); return; }
  state.token = (await res.json()).access_token; sessionStorage.setItem("token", state.token);
  start();
});
$("#logout").addEventListener("click", logout);

// --- language ---------------------------------------------------------------------------------------
function applyLanguage() {
  document.documentElement.lang = state.lang;
  document.documentElement.dir = state.lang === "ar" ? "rtl" : "ltr";
  $("#lang-toggle").textContent = state.lang === "ar" ? "English" : "العربية";
  // static texts of index.html
  document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = T(el.dataset.i18n); });
}

$("#lang-toggle").addEventListener("click", () => {
  state.lang = state.lang === "ar" ? "en" : "ar";
  localStorage.setItem("lang", state.lang);
  applyLanguage();
  if (state.token && !$("#app-view").hidden) {
    $("#mode-badge").textContent = T("Simulation mode: agents are simulated, no model is called");
    loadProjects(state.project?.id);
    if (!state.project) openView(state.currentView || "dashboard");
  }
});
applyLanguage();

// --- addresses: every page has its own URL ------------------------------------------------------------------
// /ui/<view>                         dashboard, approvals (?status=), activity, usage (?days=&project=), import, settings,
//                                    users (?user=), roles, account
// /ui/projects/<id>/<tab>            idea, requirements (?req=R-n), backlog, plans, sprints, members, skills, files
//   ?item=T-n&item_tab=attachments   a backlog item's details dialog (and its tab)
//   ?design=T-n&role=ui_designer     a task's design panel (and its role)
// Opening a page updates the address (a new history entry), so the address can be saved, shared, reloaded, and Back
// and Forward move between pages. While an address is being opened, updates replace the entry instead.
const UI_BASE = "/ui";
let applyingRoute = false;

function routePath() { return location.pathname.replace(/^\/ui\/?/, "").replace(/\/$/, ""); }

function setRoute(path, params = {}, merge = false) {
  if (!state.token) return;
  const query = merge ? new URLSearchParams(location.search) : new URLSearchParams();
  for (const [k, v] of Object.entries(params)) { if (v === null || v === undefined || v === "") query.delete(k); else query.set(k, v); }
  const qs = query.toString();
  const url = `${UI_BASE}/${path}${qs ? `?${qs}` : ""}`;
  if (url === location.pathname + location.search) return;
  history[applyingRoute ? "replaceState" : "pushState"](null, "", url);
}

// Change only some query parameters of the current page (a dialog opened or closed, a tab inside it).
function setParams(params) { setRoute(routePath(), params, true); }

// Open what the address says (on start, after sign-in, on Back/Forward).
async function applyRoute() {
  applyingRoute = true;
  try {
    const parts = routePath().split("/").filter(Boolean);
    const params = new URLSearchParams(location.search);
    if (parts[0] === "projects" && parts[1]) {
      const tab = TABS[parts[2]] ? parts[2] : null;
      const sameProject = state.project?.id === parts[1];
      const req = params.get("req");
      if (!sameProject || (tab && tab !== state.projectTab) || (req || null) !== (state.requirement?.key || null)) {
        let project;
        try { project = sameProject ? state.project : await api(`/projects/${parts[1]}`); }
        catch (err) { openView("dashboard"); flashRoute(`${T("Could not open the project in the address")}: ${err.message}`); return; }
        await openProject(project, tab, { requirementKey: req });
      }
      const item = params.get("item"), dlg = document.getElementById("item-dialog");
      if (item) await showItem(item, params.get("item_tab") || "details");
      else if (dlg?.open) dlg.close();
      const design = params.get("design");
      if (design) await showGraphics(design, params.get("role") || undefined);
      else if (document.getElementById("detail-panel")?.dataset.design) document.getElementById("detail-panel").remove();
    } else {
      const name = VIEWS[parts[0]] ? parts[0] : "dashboard";
      if (name === "users" && params.get("user") && state.currentView === "users") showUser(params.get("user"), $("#project-view"));
      else openView(name, params);
    }
  } finally { applyingRoute = false; }
}

function flashRoute(message) { $("#project-view").prepend(h("p", { class: "error", role: "alert" }, message)); }

window.addEventListener("popstate", () => { if (state.token && !$("#app-view").hidden) applyRoute(); });

async function start() {
  $("#login-view").hidden = true; $("#app-view").hidden = false; $("#logout").hidden = false; $("#guide-link").hidden = false;
  state.me = await api("/auth/me");
  const account = $("#account-link"); account.hidden = false;
  account.textContent = `${state.me.display_name}${state.me.role === "admin" ? ` · ${T("admin")}` : ""}`;
  document.querySelectorAll(".admin-only").forEach((el) => { el.hidden = state.me.role !== "admin"; });
  document.querySelectorAll(".creator-only, #new-project, #add-example").forEach((el) => { el.hidden = !state.me.can_create_projects; });
  state.catalog = await api("/llm/models");
  const simulated = state.catalog.defaults.product_owner.provider === "simulation";
  $("#mode-badge").hidden = !simulated; $("#mode-badge").textContent = T("Simulation mode: agents are simulated, no model is called");
  await loadProjects();
  await applyRoute();
  refreshApprovalCount();
  clearInterval(state.approvalTimer);
  state.approvalTimer = setInterval(() => state.token && refreshApprovalCount(), 20000);
}

// --- projects ------------------------------------------------------------------------------------
async function loadProjects(selectId) {
  const projects = await api("/projects");
  const list = $("#project-list"); list.replaceChildren();
  for (const p of projects) {
    list.append(h("li", {}, h("button", { "aria-current": String(state.project?.id === p.id), onclick: () => openProject(p) }, p.name)));
  }
  const target = projects.find((p) => p.id === selectId);
  if (target) openProject(target);
}

$("#new-project").addEventListener("click", () => renderProjectForm(null));
$("#add-example").addEventListener("click", async () => {
  try {
    const project = await api("/projects/examples/arabic-leave-portal", { method: "POST" });
    $("#example-msg").textContent = T("The example is being built; its analyses finish in a few seconds.");
    await loadProjects(project.id);
  } catch (err) { $("#example-msg").textContent = err.message; }
});

const TABS = { idea: () => renderIdea, requirements: () => renderRequirements, backlog: () => renderBacklog, plans: () => renderPlans, sprints: () => renderSprints, releases: () => renderReleases, code: () => renderCode, members: () => renderMembers, skills: () => renderSkills, files: () => renderFiles };
const ideaPassed = (p) => ["approved", "skipped"].includes(p.inception_status);

async function openProject(project, tab, { requirementKey } = {}) {
  clearTimers(); state.project = project; state.requirement = null; state.access = null;
  if (requirementKey) state.requirement = { key: requirementKey, id: null, title: "" };  // opened from the address
  state.projectTab = undefined;
  try { state.access = await api(`/projects/${project.id}/access`); } catch (err) { $("#project-view").replaceChildren(h("p", { class: "error" }, err.message)); return; }
  if (state.project !== project) return;
  document.querySelectorAll("[data-view]").forEach((b) => b.removeAttribute("aria-current"));
  tab = tab || (ideaPassed(project) ? "requirements" : "idea");
  document.querySelectorAll("#project-list button").forEach((b) => b.setAttribute("aria-current", String(b.textContent === project.name)));
  const view = $("#project-view"); view.replaceChildren($("#tpl-project").content.cloneNode(true));
  view.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = T(el.dataset.i18n); });
  $(".project-name", view).textContent = project.name;
  $(".project-name", view).append(" ", h("span", { class: "chip role-chip" }, roleLabel(state.access.role)), " ",
    h("button", { type: "button", class: "ghost small export-project", "data-perm": "project.edit", title: T("Download the project with all its data and files, to import here or on another installation"),
      onclick: async (ev) => { const b = ev.currentTarget; b.disabled = true; const label = b.textContent; b.textContent = T("Preparing the export…");
        try { await download(`/projects/${project.id}/export`, `${project.machine_name}-export.zip`); } catch (err) { alert(err.message); }
        finally { b.disabled = false; b.textContent = label; } } }, `⤓ ${T("Export project")}`));
  const select = (name) => {
    view.querySelectorAll("[role=tab]").forEach((x) => x.setAttribute("aria-selected", String(x.dataset.tab === name)));
    if (state.projectTab !== undefined && state.projectTab !== name && !applyingRoute) state.requirement = null;
    state.projectTab = name;
    const keep = name === "requirements" ? Object.fromEntries(["q", "status", "priority"].map((k) => [k, new URLSearchParams(location.search).get(k)]).filter(([, v]) => v && applyingRoute)) : {};
    setRoute(`projects/${project.id}/${name}`, { ...keep, ...(name === "requirements" && state.requirement ? { req: state.requirement.key } : {}) });
    clearTimers(); TABS[name]()($(".tab-body", view));
  };
  view.querySelectorAll("[role=tab]").forEach((b) => b.addEventListener("click", () => select(b.dataset.tab)));
  select(tab);
}

// --- project brief form -------------------------------------------------------------------------------
const lines = (text) => text.split("\n").map((x) => x.trim()).filter(Boolean);
const LINK_KINDS = ["benchmark", "competitor", "inspiration", "reference", "documentation"];

function renderProjectForm(existing) {
  clearTimers();
  const b = existing?.brief || {};
  const field = (label, name, value, hint, tag = "input") => h("label", {}, label,
    hint ? h("span", { class: "hint" }, hint) : null,
    tag === "input" ? h("input", { name, value: value || "" }) : h("textarea", { name }, value || ""));
  const linkRows = h("div", { class: "stack" });
  const optionsFields = analysisOptionsFields(existing?.analysis_options || {});
  const addLink = (link = {}) => {
    const row = h("div", { class: "link-row" },
      h("input", { placeholder: "https://...", value: link.url || "", "aria-label": "Link URL" }),
      h("input", { placeholder: "Title", value: link.title || "", "aria-label": "Link title" }),
      h("select", { "aria-label": "Link type" }, ...LINK_KINDS.map((k) => h("option", { selected: k === (link.kind || "benchmark") }, k))),
      h("input", { placeholder: "What to look at", value: link.notes || "", "aria-label": "Link notes" }),
      h("button", { type: "button", class: "ghost", onclick: () => row.remove(), "aria-label": "Remove link" }, "×"));
    linkRows.append(row);
  };
  (existing?.links || []).forEach(addLink);
  const images = h("input", { type: "file", accept: "image/png,image/jpeg,image/gif,image/webp", multiple: true });
  const msg = h("p", { class: "error", role: "alert" });
  const form = h("form", { class: "card stack project-form", onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const links = [...linkRows.children].map((r) => { const [url, title, kind, notes] = r.querySelectorAll("input, select");
      return { url: url.value.trim(), title: title.value, kind: kind.value, notes: notes.value }; }).filter((l) => l.url);
    const body = { name: f.get("name"), name_en: f.get("name_en") || "", description: f.get("description"), links, language: f.get("language"),
      analysis_options: optionsFields.read(),
      brief: { problem: f.get("problem"), target_users: f.get("target_users"), goals: lines(f.get("goals")),
               examples: lines(f.get("examples")), constraints: f.get("constraints"),
               success_metrics: lines(f.get("success_metrics")), notes: f.get("notes"),
               ...Object.fromEntries(SCOPE_FIELDS.map(([k]) => [k, lines(f.get(k) || "")])) } };
    try {
      let project;
      if (existing) project = await api(`/projects/${existing.id}`, { method: "PATCH", body });
      else project = await api("/projects", { method: "POST", body: { ...body, skip_inception: f.get("skip") === "on" } });
      for (const file of images.files) {
        const data = new FormData(); data.append("file", file); data.append("caption", file.name);
        await api(`/projects/${project.id}/assets`, { method: "POST", form: data });
      }
      await loadProjects(); openProject(project, existing ? "idea" : undefined);
    } catch (err) { flash(msg, err.message, false); }
  } },
    h("h1", {}, existing ? `Edit brief · ${existing.name}` : "New project"),
    h("p", { class: "muted" }, "The richer the brief, the better the agents understand the idea. Only the name is required."),
    h("label", {}, "Project name", h("input", { name: "name", required: true, minlength: 2, value: existing?.name || "" })),
    h("label", {}, "English name (machine name for folders)", h("input", { name: "name_en", dir: "ltr", maxlength: 200, value: existing?.name_en || "", placeholder: "e.g. Product Price" }),
      existing?.machine_name ? h("span", { class: "muted small" }, `Machine name: ${existing.machine_name}`) : null),
    field("The idea", "description", existing?.description, "What you want to build, in a few sentences", "textarea"),
    h("div", { class: "grid-2col" },
      field("Problem", "problem", b.problem, "What problem does it solve, and for whom?", "textarea"),
      field("Target users", "target_users", b.target_users, "Roles and their context, comma-separated", "textarea"),
      field("Goals", "goals", (b.goals || []).join("\n"), "One per line", "textarea"),
      field("Examples", "examples", (b.examples || []).join("\n"), "Concrete scenarios, one per line", "textarea"),
      field("Constraints", "constraints", b.constraints, "Budget, deadline, technology, regulation, languages", "textarea"),
      field("Success metrics", "success_metrics", (b.success_metrics || []).join("\n"), "One per line", "textarea")),
    h("div", { class: "grid-2col" }, ...SCOPE_FIELDS.map(([k, label, hint]) => field(label, k, (b[k] || []).join("\n"), hint, "textarea"))),
    field("Notes", "notes", b.notes, null, "textarea"),
    h("label", {}, "Project language", h("span", { class: "hint" }, "Language the agents write in"),
      h("select", { name: "language" }, h("option", { value: "en", selected: (existing?.language || state.lang) === "en" }, "English"),
        h("option", { value: "ar", selected: (existing?.language || state.lang) === "ar" }, "العربية"))),
    h("fieldset", {}, h("legend", {}, "Requirement analysis"), optionsFields.element),
    h("fieldset", {}, h("legend", {}, "Benchmark and reference links"), linkRows,
      h("button", { type: "button", class: "ghost", onclick: () => addLink() }, "+ Add link")),
    h("label", {}, "Images", h("span", { class: "hint" }, "Mockups, sketches, screenshots of current tools or benchmarks (PNG, JPEG, GIF, WebP)"), images),
    existing ? null : h("label", { class: "row" }, h("input", { type: "checkbox", name: "skip", style: "width:auto" }),
      "Existing product: skip the idea analysis"),
    msg, h("div", { class: "row" }, h("button", { type: "submit" }, existing ? "Save brief" : "Create project"),
      h("button", { type: "button", class: "ghost", onclick: () => existing ? openProject(existing, "idea") : $("#project-view").replaceChildren() }, "Cancel")));
  if (!existing) addLink();
  $("#project-view").replaceChildren(form);
}

// --- idea analysis ------------------------------------------------------------------------------------------
const IDEA_AGENTS = ["idea_analyst", "market_researcher", "product_strategist", "experience_designer"];
Object.assign(AGENT_NAMES, { graphic_designer: "Graphic Designer", task_ux_designer: "UX Designer (task)", ui_designer: "UI Designer", requirements_learner: "Requirements Learner", delivery_planner: "Delivery Planner", idea_analyst: "Idea Analyst", market_researcher: "Market Researcher", product_strategist: "Product Strategist",
  experience_designer: "Experience Designer",
  backend_developer: "Backend Developer", frontend_developer: "Frontend Developer", code_reviewer: "Code Reviewer",
  security_reviewer: "Security Reviewer", ux_reviewer: "UX Reviewer", tester: "Tester", devops_engineer: "DevOps Engineer",
  skill_improver: "Skill Improver" });
const RECOMMENDATION_CLASS = { proceed: "ok-box", refine: "warn-box", reconsider: "bad-box" };

// The project's analysis options: the QA level and the agents that do not run (the QA Engineer when quality is off).
const QUALITY_LEVELS = { full: "Full: every kind of test scenario", light: "Light: essential scenarios, no new constraints",
  functional: "Functional only: does it work", off: "Off: no QA Engineer" };
const SKIPPABLE = ["business_analyst", "ux_designer", "solution_architect", "qa_tester", "scrum_master"];
function projectSkips() {
  const o = state.project?.analysis_options || {};
  return [...new Set([...(o.skip || []), ...(o.quality === "off" ? ["qa_tester"] : [])])];
}

const TESTING_LEVELS = { basic: "Basic: main success paths only (fast, few tokens)", important: "Important: adds the likely failures",
  advanced: "Advanced: states, navigation, edge cases", professional: "Professional: layout, accessibility, regressions", legendary: "Legendary: everything" };
function analysisOptionsFields(options = {}) {
  const testing = h("select", { "aria-label": T("Testing level") }, ...Object.entries(TESTING_LEVELS).map(([k, v]) => h("option", { value: k }, T(v))));
  testing.value = ({ standard: "important", thorough: "advanced" })[options.testing] || options.testing || "basic";
  const work = h("select", { "aria-label": T("How the developers and the Tester work") },
    h("option", { value: "folder" }, T("In the task's folder, like Claude Code in an IDE (recommended)")),
    h("option", { value: "answer" }, T("One answer with whole files per call (former way)")));
  work.value = options.agent_work || "folder";
  const boxes = SKIPPABLE.map((k) => { const c = h("input", { type: "checkbox", style: "width:auto", value: k }); c.checked = (options.skip || []).includes(k); return c; });
  const roleBoxes = Object.keys(DESIGN_ROLES).map((k) => { const c = h("input", { type: "checkbox", style: "width:auto", value: k }); c.checked = !!options[k]; return c; });
  const element = h("div", { class: "stack" },
    h("label", {}, T("Testing level"), h("span", { class: "hint" }, T("How much testing the agents plan and write: the QA Engineer in analysis, the developers' own tests and the Tester after implementation. Basic saves the most time and tokens.")), testing),
    h("label", {}, T("How the developers and the Tester work"), h("span", { class: "hint" }, T("With Claude Code: in a copy of the task's branch, where they read only what they need, edit the files and run the tests themselves in one session. Fewer tokens and fewer rounds. Other models always answer with whole files.")), work),
    h("div", {}, h("div", { class: "small" }, T("Agents that do not run in requirement analyses (the Product Owner always runs)")),
      h("div", { class: "row wrap" }, ...SKIPPABLE.map((k, i) => h("label", { class: "row" }, boxes[i], T(AGENT_NAMES[k]))))),
    h("div", {}, h("div", { class: "small" }, T("Optional design roles for tasks (they run only when you ask, or when you ask the suggested roles)")),
      h("div", { class: "row wrap" }, ...Object.entries(DESIGN_ROLES).map(([k, r], i) => h("label", { class: "row" }, roleBoxes[i], `${r.icon} ${T(r.label)}`)))));
  return { element, read: () => ({ quality: options.quality === "off" ? "off" : (options.quality || "light"), testing: testing.value, agent_work: work.value, skip: boxes.filter((b) => b.checked).map((b) => b.value),
    ...Object.fromEntries(roleBoxes.map((b) => [b.value, b.checked])) }) };
}

function renderAnalysisSettings(body) {
  const fields = analysisOptionsFields(state.project.analysis_options || {});
  const msg = h("span", { class: "small", role: "status" });
  return h("details", { class: "card", "data-perm": "project.edit" }, h("summary", {}, h("strong", {}, "Analysis settings"),
      h("span", { class: "muted small" }, ` · ${T("Testing level")}: ${T(((state.project.analysis_options || {}).testing) || "basic")}${projectSkips().length ? ` · ${T("skipped")}: ${projectSkips().map((k) => T(AGENT_NAMES[k])).join(", ")}` : ""}`)),
    fields.element, h("div", { class: "row" }, h("button", { class: "secondary small", onclick: async () => {
      try { state.project = await api(`/projects/${state.project.id}`, { method: "PATCH", body: { analysis_options: fields.read() } }); flash(msg, T("Saved")); renderRequirements(body); }
      catch (err) { flash(msg, err.message, false); } } }, "Save"), msg));
}

function modelChooser(agentKeys) {
  const def = h("select", { "aria-label": "Default model" }, ...modelOptions(false));
  const d = state.catalog.defaults[agentKeys[0]];
  def.value = `${d.provider}|${d.model}`;
  tintSelect(def);
  const defEffort = effortSelect();
  const skippable = agentKeys.length === PIPELINE.length && agentKeys.every((k, i) => k === PIPELINE[i]);
  const preSkip = new Set(skippable ? projectSkips() : []);
  const per = agentKeys.map((key) => {
    const skip = skippable && key !== "product_owner" ? h("input", { type: "checkbox", style: "width:auto", "aria-label": `Skip ${AGENT_NAMES[key]}` }) : null;
    if (skip) skip.checked = preSkip.has(key);
    return { key, skip, select: tintSelect(h("select", { "aria-label": `${AGENT_NAMES[key]} model` }, ...modelOptions(true))), effort: effortSelect() };
  });
  const element = h("div", {}, h("div", { class: "row" }, h("label", {}, "Model for all agents", def), h("label", {}, "Effort", defEffort)),
    h("details", { open: preSkip.size > 0 }, h("summary", {}, skippable ? "Choose a model per agent, or skip agents" : "Choose a model per agent"),
      h("table", { class: "models-table" }, skippable ? h("thead", {}, h("tr", {}, h("th", {}, "Agent"), h("th", {}, "Model"), h("th", {}, "Effort"), h("th", {}, "Skip"))) : null,
        h("tbody", {}, ...per.map((a) => h("tr", {}, h("td", {}, AGENT_NAMES[a.key]), h("td", {}, a.select), h("td", {}, a.effort),
          skippable ? h("td", {}, a.skip || h("span", { class: "muted small" }, T("always runs"))) : null))))));
  const read = () => { const agents = {}; for (const a of per) { const c = readChoice(a.select, a.effort); if (c) agents[a.key] = c; }
    const skip = per.filter((a) => a.skip?.checked).map((a) => a.key);
    return { default: readChoice(def, defEffort), agents, ...(skippable ? { skip } : {}) }; };
  return { element, read };
}

async function assetImage(asset) {
  const img = h("img", { alt: asset.caption || asset.filename, class: "thumb" });
  api(`/project-assets/${asset.id}/file`, { raw: true }).then(async (res) => { img.src = URL.createObjectURL(await res.blob()); });
  return h("figure", {}, img, h("figcaption", {}, asset.caption || asset.filename),
    h("button", { class: "ghost small", "data-perm": "project.edit", onclick: async () => { await api(`/project-assets/${asset.id}`, { method: "DELETE" }); renderIdea($("#project-view .tab-body")); } }, "Remove"));
}

// The scope the owner already knows; every agent receives these fields and covers each item.
const SCOPE_FIELDS = [
  ["main_requirements", "Main requirements", "One per line; the agents cover each one"],
  ["pages", "Pages", "One per line, with what is on it. E.g. “Price history: lowest, highest, purchase dates”"],
  ["screens", "Screens", "One per line, with what is on it. E.g. “Scan: camera view, barcode frame, manual entry”"],
  ["features", "Features", "One per line; important features to include"]];

async function renderIdea(body) {
  const view = state.view;
  const [project, data, assets] = await Promise.all([api(`/projects/${state.project.id}`),
    api(`/projects/${state.project.id}/inception`), api(`/projects/${state.project.id}/assets`)]);
  if (view !== state.view) return;
  state.project = project;
  const b = project.brief || {};
  const list = (items) => items && items.length ? h("ul", {}, ...items.map((i) => h("li", {}, i))) : h("span", { class: "muted" }, "not provided");
  const text = (t) => t ? h("span", {}, t) : h("span", { class: "muted" }, "not provided");
  const upload = h("input", { type: "file", accept: "image/png,image/jpeg,image/gif,image/webp", "aria-label": "Add an image" });
  const caption = h("input", { placeholder: "Caption", "aria-label": "Image caption" });
  const msg = h("p", { class: "error", role: "alert" });
  const briefView = h("div", {},
    h("p", { dir: "auto", class: "pre-line" }, text(project.description)),
    h("div", { class: "grid-2col" },
      h("div", {}, h("h3", {}, "Problem"), text(b.problem)), h("div", {}, h("h3", {}, "Target users"), text(b.target_users)),
      h("div", {}, h("h3", {}, "Goals"), list(b.goals)), h("div", {}, h("h3", {}, "Examples"), list(b.examples)),
      h("div", {}, h("h3", {}, "Constraints"), text(b.constraints)), h("div", {}, h("h3", {}, "Success metrics"), list(b.success_metrics))),
    h("div", { class: "grid-2col scope" }, ...SCOPE_FIELDS.map(([k, label]) => h("div", {}, h("h3", {}, label), list(b[k])))),
    b.notes ? h("div", {}, h("h3", {}, "Notes"), h("p", { dir: "auto", class: "pre-line" }, b.notes)) : null);
  const editBtn = h("button", { class: "ghost", "data-perm": "project.edit", onclick: () => {
    editBtn.hidden = true;
    briefView.replaceWith(briefEditor(project, {
      cancel: () => renderIdea(body),
      save: async (reanalyse) => {
        await api(`/projects/${project.id}`, { method: "PATCH", body: readBrief() });
        if (reanalyse) await api(`/projects/${project.id}/inception/analyze`, { method: "POST", body: { models: chooser.read(), from_step: null } });
        renderIdea(body);
      }, canReanalyse: !(data.latest_run && ["queued", "running"].includes(data.latest_run.status)),
      waiting: data.latest_run?.status === "awaiting_approval" }));
  } }, "Edit brief");
  let readBrief = () => ({});
  const briefEditor = (p, opts) => {
    const bb = p.brief || {};
    const area = (label, value, hint, rows = 3) => { const t = h("textarea", { rows: String(rows), dir: "auto", "aria-label": label }); t.value = value || "";
      return { t, el: h("label", {}, label, hint ? h("span", { class: "hint" }, hint) : null, t) }; };
    const one = (label, value) => { const i = h("input", { dir: "auto", "aria-label": label }); i.value = value || ""; return { t: i, el: h("label", {}, label, i) }; };
    const f = { name: one("Project name", p.name), name_en: one("English name (machine name for folders)", p.name_en),
      description: area("The idea", p.description, "What you want to build, in a few sentences", 4),
      problem: area("Problem", bb.problem), target_users: area("Target users", bb.target_users),
      goals: area("Goals", (bb.goals || []).join("\n"), "One per line"), examples: area("Examples", (bb.examples || []).join("\n"), "Concrete scenarios, one per line"),
      constraints: area("Constraints", bb.constraints), success_metrics: area("Success metrics", (bb.success_metrics || []).join("\n"), "One per line"),
      notes: area("Notes", bb.notes) };
    for (const [k, label, hint] of SCOPE_FIELDS) f[k] = area(label, (bb[k] || []).join("\n"), hint, 4);
    f.name_en.t.setAttribute("dir", "ltr");
    readBrief = () => ({ name: f.name.t.value.trim(), name_en: f.name_en.t.value.trim(), description: f.description.t.value,
      brief: { ...bb, problem: f.problem.t.value, target_users: f.target_users.t.value, goals: lines(f.goals.t.value),
               examples: lines(f.examples.t.value), constraints: f.constraints.t.value, success_metrics: lines(f.success_metrics.t.value),
               notes: f.notes.t.value, ...Object.fromEntries(SCOPE_FIELDS.map(([k]) => [k, lines(f[k].t.value)])) } });
    const emsg = h("p", { class: "error", role: "alert" });
    const go = (reanalyse) => async () => {
      if (reanalyse && opts.waiting && !confirm(T("Re-analysing replaces the analysis that is waiting for your decision. Continue?"))) return;
      try { await opts.save(reanalyse); } catch (err) { flash(emsg, err.message, false); }
    };
    return h("div", { class: "stack brief-editor" },
      h("p", { class: "muted" }, "Change any field or add to it, then save. Save and re-analyse runs the idea analysis again with the updated brief (your earlier answers are kept)."),
      h("div", { class: "grid-2col" }, f.name.el, f.name_en.el), f.description.el,
      h("div", { class: "grid-2col" }, f.problem.el, f.target_users.el, f.goals.el, f.examples.el, f.constraints.el, f.success_metrics.el),
      h("div", { class: "grid-2col" }, ...SCOPE_FIELDS.map(([k]) => f[k].el)), f.notes.el, emsg,
      h("div", { class: "row" }, h("button", { onclick: go(true), disabled: !opts.canReanalyse, "data-perm": "agents.run" }, "Save and re-analyse"),
        h("button", { class: "secondary", onclick: go(false) }, "Save"),
        h("button", { class: "ghost", onclick: opts.cancel }, "Cancel"),
        h("button", { class: "ghost", onclick: () => renderProjectForm(p) }, "Links, language and images…")));
  };
  const briefCard = h("div", { class: "card" },
    h("div", { class: "row" }, h("h2", { style: "flex:1" }, "Project brief"), statusBadge(project.inception_status), editBtn),
    briefView,
    h("h3", {}, "Links"),
    project.links.length ? h("ul", {}, ...project.links.map((l) => h("li", {}, h("span", { class: "chip" }, l.kind), " ",
      h("a", { href: l.url, target: "_blank", rel: "noopener noreferrer" }, l.title || l.url), l.notes ? ` — ${l.notes}` : ""))) : h("p", { class: "muted" }, "No links yet."),
    h("h3", {}, "Images"), h("div", { class: "gallery" }, ...(await Promise.all(assets.map(assetImage)))),
    h("div", { class: "row", "data-perm": "project.edit" }, upload, caption, h("button", { class: "secondary", onclick: async () => {
      if (!upload.files.length) return flash(msg, "Choose an image first", false);
      const form = new FormData(); form.append("file", upload.files[0]); form.append("caption", caption.value);
      try { await api(`/projects/${project.id}/assets`, { method: "POST", form }); renderIdea(body); } catch (err) { flash(msg, err.message, false); }
    } }, "Add image")), msg);

  const run = data.latest_run;
  const chooser = modelChooser(IDEA_AGENTS);
  const running = run && ["queued", "running"].includes(run.status);
  const waiting = run && run.status === "awaiting_approval";
  const approved = project.inception_status === "approved";
  const runMsg = h("p", { class: "error", role: "alert" });
  const skipReason = h("input", { placeholder: "Why skip? (e.g. existing product)", "aria-label": "Reason to skip" });
  const fromStep = h("select", { "aria-label": "Start from" }, h("option", { value: "" }, "All agents, from the start"),
    ...IDEA_AGENTS.slice(1).map((k) => h("option", { value: k }, `From the ${AGENT_NAMES[k]} (reuse the earlier agents)`)));
  fromStep.disabled = !run;
  const startLabel = !run ? "Analyse the idea" : approved ? "Re-analyse to improve" : waiting ? "Analyse again (replaces the waiting analysis)" : "Analyse the idea again";
  const startCard = h("div", { class: "card" }, h("h2", {}, "Idea analysis"),
    h("p", { class: "muted" }, "Three agents assess the idea, look for similar ideas (known products, your benchmark links, and other projects on this platform), and recommend proceed, refine or reconsider. When you approve, the proposed features become this project's first requirements."),
    approved ? h("p", { class: "ok" }, "The idea is approved; continue in the Requirements tab. You can still re-analyse it to improve the brief and add new requirements; the idea stays approved meanwhile.")
      : project.inception_status === "skipped" ? h("p", { class: "muted" }, "The idea analysis was skipped for this project. You can still run it.") : null,
    h("div", {}, chooser.element, runMsg,
      h("div", { class: "row" }, h("label", {}, "Start from", fromStep), h("button", { disabled: running, "data-perm": "agents.run", onclick: async () => {
        try { await api(`/projects/${project.id}/inception/analyze`, { method: "POST", body: { models: chooser.read(), from_step: fromStep.value || null } }); renderIdea(body); }
        catch (err) { flash(runMsg, err.message, false); }
      } }, startLabel),
      ideaPassed(project) || running || waiting ? null : h("span", { class: "row", "data-perm": "approvals.decide" }, skipReason, h("button", { class: "ghost", onclick: async () => {
        try { await api(`/projects/${project.id}/inception/skip`, { method: "POST", body: { reason: skipReason.value } }); renderIdea(body); }
        catch (err) { flash(runMsg, err.message, false); }
      } }, "Skip")))));
  body.replaceChildren(briefCard, renderAdditions(project, data.additions || [], body), startCard);
  const techSlot = h("div", {});
  if (ideaPassed(project) || project.inception_status === "approved") body.append(techSlot);
  technologyStep(project, techSlot);
  if (!run) return;
  const ideaPipe = renderPipeline(run, () => renderIdea(body));
  body.append(ideaPipe, consoleView(run.id, ["queued", "running"].includes(run.status)));
  if (["queued", "running"].includes(run.status)) {
    livePipeline(ideaPipe, async () => (await api(`/projects/${state.project.id}/inception`)).latest_run, () => renderIdea(body), () => renderIdea(body));
    return;
  }
  if (run.status === "failed") body.append(h("div", { class: "card" }, h("p", { class: "error" }, run.error),
    h("button", { "data-perm": "agents.run", onclick: async () => { await api(`/inception-runs/${run.id}/resume`, { method: "POST" }); renderIdea(body); } }, "Resume")));
  const out = data.outputs;
  if (out.product_strategist) body.append(renderIdeaResults(out, data, run));
  const again = () => { loadProjects(); refreshApprovalCount(); renderIdea(body); };
  if (run.status === "awaiting_approval") {
    const questions = renderQuestions(run, again);
    body.append(questions);
    if (data.proposed_brief && Object.keys(data.proposed_brief).length) body.append(renderProposedBrief(data.proposed_brief));
    body.append(renderDecision(run, body, { ideaStage: true, briefChanges: Object.keys(data.proposed_brief || {}).length, onDone: again,
      beforeDecide: questions.saveAnswers }));
  } else if (run.answers.length) body.append(renderAnswerHistory(run.answers));
}

// The Technology step, at the start of the life cycle: the technology (suggested by the idea analysis, confirmed by
// you) and the project's first output, a hello world built the right way, made into the first version.
async function technologyStep(project, slot) {
  let t;
  try { t = await api(`/projects/${project.id}/technology`); } catch { return; }
  const again = () => technologyStep(project, slot);
  const msg = h("p", { role: "status" });
  const chosen = t.chosen.preset;
  const pick = h("select", { "aria-label": T("Technology") }, ...t.presets.map((x) => h("option", { value: x.key, disabled: x.status !== "ready" }, `${T(x.label)}${x.status === "ready" ? "" : ` (${T(x.status === "draft" ? "not built yet" : x.status)})`}`)));
  pick.value = chosen || (t.presets.some((x) => x.key === t.suggestion.preset && x.status === "ready") ? t.suggestion.preset : (t.presets.find((x) => x.status === "ready")?.key || ""));
  const notes = h("textarea", { rows: 2, dir: "auto", placeholder: T("Your notes for the agents (optional), e.g. minimum Android version, packages, style"), "aria-label": T("Notes") });
  notes.value = t.chosen.notes || "";
  const about = h("div", { class: "muted small" });
  const show = () => { const x = t.presets.find((y) => y.key === pick.value); if (!x) return about.replaceChildren(); about.replaceChildren(h("p", {}, T(x.summary)), h("p", {}, `${T("Tests")}: `, h("code", {}, x.test_command), x.build ? ` · ${T("Each version is built into")}: ${T(x.build)}` : ""), x.limits ? h("p", { class: "warn" }, `${T("Limits")}: ${x.limits}`) : null); };
  pick.addEventListener("change", show); show();
  const describe = stackDescriber(project.id, t.suggestion.preset ? "" : (t.suggestion.description || ""), t.presets.filter((x) => x.status !== "ready"), again);
  const f = t.first || {};
  const working = f.status === "working";
  const confirmBtn = h("button", { "data-perm": "project.edit", disabled: working, onclick: async () => {
    confirmBtn.disabled = true;
    try { await api(`/projects/${project.id}/technology`, { method: "PUT", body: { preset: pick.value, notes: notes.value, make_first: !t.started } }); again(); }
    catch (err) { confirmBtn.disabled = false; flash(msg, err.message, false); }
  } }, t.started ? T("Save the technology") : `🚀 ${T("Confirm and make the first version")}`);
  const by = { product_strategist: T("Suggested by the idea analysis"), keywords: T("Suggested from the words of the idea"), default: T("Suggested") }[t.suggestion.by] || T("Suggested");
  const v = f.version;
  const apk = v && v.build && Object.entries(v.build.parts || {}).find(([, p]) => p.status === "ready");
  const progress = f.status ? h("div", { class: `first-version ${f.status}` },
    h("strong", {}, { working: `⏳ ${T(f.message || "Working…")}`, ready: `✔ ${T(f.message || "First version made")}`, failed: `✖ ${T(f.message || "The first version was not made")}` }[f.status]),
    f.error ? h("pre", { class: "console small" }, f.error) : null,
    v ? h("p", { class: "small" }, `${T("Version")} ${v.name} · ${T(v.status)}`, v.build ? ` · ${T("App")}: ${T(v.build.status)}` : "",
      apk ? [" ", h("button", { class: "small", onclick: () => download(`/versions/${v.id}/app?part=${encodeURIComponent(apk[0])}`, apk[1].file) }, `📱 ${T("Download the app")}`)] : null,
      " ", h("button", { class: "ghost small", onclick: () => document.querySelector(`[data-tab="releases"]`)?.click() }, T("Open Releases"))) : null) : null;
  const done = chosen && (t.started || f.status === "ready");
  slot.replaceChildren(h("details", { class: "card tech-step", open: !done || working },
    h("summary", {}, h("strong", {}, `🧱 ${T("Technology & first version")}`), " ",
      chosen ? h("span", { class: "status active" }, T(t.presets.find((x) => x.key === chosen)?.label || chosen)) : h("span", { class: "status pending" }, T("not chosen yet"))),
    h("p", { class: "muted" }, T("Before the requirements are analysed and any code is written, the project needs its technology: what the product is (a mobile app, a website, a service) and what it is built with. Every agent follows it. Confirming it makes the project's first output, a hello world with the project's name and idea, built and tested the right way, as the first version.")),
    !chosen ? h("p", { class: "suggestion-line" }, `💡 ${by}: `, h("strong", {}, T(t.suggestion.label)), ` — ${t.suggestion.reason}`) : null,
    pick, about, notes, h("div", { class: "row" }, confirmBtn), msg, progress, describe,
    t.required && !chosen ? h("p", { class: "muted small" }, T("Requirement analysis and the developer agents wait for this step.")) : null));
  if (working || v?.status === "building" || v?.build?.status === "building") setTimeout(() => { if (slot.isConnected) again(); }, 4000);
}

// Any technology, on demand: describe it, the Environment Engineer drafts its profile, you review it and approve the
// build; nothing is built or downloaded before that. Drafts and failed builds are listed with their review.
function stackDescriber(pid, suggested, pending, again) {
  const text = h("input", { dir: "auto", value: suggested || "", placeholder: T("e.g. Laravel 11 web app with MySQL, a SwiftUI iOS app, a Go REST API"), "aria-label": T("Describe the technology") });
  const msg = h("p", { class: "small", role: "status" });
  const ask = h("button", { class: "ghost small", "data-perm": "project.edit", onclick: async () => {
    ask.disabled = true; flash(msg, T("The Environment Engineer is drafting the environment… (a minute or two)"), true);
    try { const p = await api(`/projects/${pid}/stacks/draft`, { method: "POST", body: { request: text.value } }); reviewStack(pid, p.key, again); flash(msg, "", true); }
    catch (err) { flash(msg, err.message, false); } finally { ask.disabled = false; }
  } }, `🛠 ${T("Draft its environment")}`);
  return h("details", { class: "stack-describe", open: !!suggested || pending.length > 0 },
    h("summary", { class: "small" }, T("Another technology (any stack: built on demand)")),
    h("p", { class: "muted small" }, T("Describe the technology. The Environment Engineer drafts how to build and work with it (its sandbox, install, test, build and what each version delivers); you review it and approve the build. Nothing is downloaded before your approval.")),
    h("div", { class: "row" }, text, ask), msg,
    pending.length ? h("ul", { class: "small" }, ...pending.map((x) => h("li", {}, `${T(x.label)} · ${T(x.status)} `, h("button", { class: "ghost small", onclick: () => reviewStack(pid, x.key, again) }, T("Review"))))) : null);
}

async function reviewStack(pid, key, again) {
  let p;
  try { p = await api(`/projects/${pid}/stacks/${key}`); } catch (err) { alert(err.message); return; }
  const msg = h("p", { role: "status" });
  const field = (name, rows = 2, mono = false) => { const el = h("textarea", { rows, dir: "auto", class: mono ? "mono-area" : "" }); el.value = typeof p[name] === "string" ? p[name] : JSON.stringify(p[name], null, 2); el.dataset.name = name; el.dataset.json = typeof p[name] === "string" ? "" : "1"; return el; };
  const fields = [["label", 1], ["summary", 2], ["deliverable", 1], ["rules", 6, true], ["dockerfile", 10, true], ["install_command", 2, true],
    ["test_command", 2, true], ["create_commands", 3, true], ["hello_files", 8, true], ["build", 4, true], ["run", 4, true], ["limits", 2]].map(([n, r, m]) => [n, field(n, r, m)]);
  const editable = p.source !== "builtin" && p.status !== "building";
  const read = () => Object.fromEntries(fields.map(([n, el]) => [n, el.dataset.json ? JSON.parse(el.value || "null") : el.value]));
  const save = h("button", { class: "ghost", "data-perm": "project.edit", disabled: !editable, onclick: async () => {
    try { p = await api(`/projects/${pid}/stacks/${key}`, { method: "PATCH", body: read() }); flash(msg, T("Saved"), true); } catch (err) { flash(msg, err.message, false); }
  } }, T("Save changes"));
  const build = h("button", { "data-perm": "project.edit", disabled: !editable, onclick: async () => {
    if (!confirm(T("Build this environment now? Its base image and tools (from the Dockerfile) are downloaded and built on this machine; it can take several minutes and some GB of disk."))) return;
    try { await api(`/projects/${pid}/stacks/${key}`, { method: "PATCH", body: read() }); await api(`/projects/${pid}/stacks/${key}/build`, { method: "POST" }); flash(msg, T("Building… this panel updates by itself."), true); setTimeout(() => reviewStack(pid, key, again), 5000); }
    catch (err) { flash(msg, err.message, false); }
  } }, `✅ ${T("Approve and build")}`);
  const logView = p.log.length ? h("details", { open: p.status !== "ready" }, h("summary", { class: "small" }, T("Build log")),
    h("pre", { class: "console" }, ...p.log.map((l) => h("div", { class: `cl ${l.stream}` }, h("span", { class: "tx" }, l.text))))) : null;
  panel(`🛠 ${T(p.label)}`,
    h("p", {}, statusBadge(p.status === "ready" ? "done" : p.status === "failed" ? "failed" : "pending"), ` ${T(p.status)} · ${p.source === "agent" ? T("drafted by the Environment Engineer") : p.source}`, p.request ? ` · “${p.request}”` : ""),
    p.limits ? h("p", { class: "warn" }, `${T("Limits")}: ${p.limits}`) : null,
    h("p", { class: "muted small" }, T("Review it: the Dockerfile is what will be built, the install command is the only step with network, the test command must pass on the hello-world files, and the build makes what each version delivers. {{name}}, {{idea}} and {{package}} in the files are replaced by the project's.")),
    ...fields.map(([n, el]) => h("label", {}, n, el)),
    h("div", { class: "row" }, save, build), msg, logView);
  if (p.status === "building") setTimeout(() => { if ($("#detail-panel")) reviewStack(pid, key, again); }, 5000);
  else if (p.status === "ready" && again) again();
}

// Features and requirements the owner adds from the Idea page: fold them into the idea, or make requirement cards.
function renderAdditions(project, additions, body) {
  const msg = h("p", { role: "status" });
  const items = itemRows("Feature");
  const target = h("select", { "aria-label": "What to do with it" },
    h("option", { value: "idea" }, "Add them to the idea and re-analyse"),
    h("option", { value: "requirement" }, "Create the requirement cards now"));
  const fromStep = h("select", { "aria-label": "Re-analyse from" },
    ...IDEA_AGENTS.map((k, i) => h("option", { value: i ? k : "" }, i ? `From the ${AGENT_NAMES[k]}` : "All idea agents")));
  fromStep.value = "product_strategist";
  const analyse = h("input", { type: "checkbox", style: "width:auto" });
  const reqChooser = modelChooser(PIPELINE);
  const ideaOpts = h("div", { class: "row" }, h("label", {}, "Re-analyse from", fromStep));
  const reqOpts = h("div", {}, h("label", { class: "row" }, analyse, "Analyse them now with the requirement agents (Product Owner → Scrum Master)"),
    h("div", { class: "req-models" }, reqChooser.element));
  const sync = () => { ideaOpts.hidden = target.value !== "idea"; reqOpts.hidden = target.value !== "requirement";
    reqOpts.querySelector(".req-models").hidden = !analyse.checked; };
  target.addEventListener("change", sync); analyse.addEventListener("change", sync); sync();
  const add = async () => {
    try {
      const list = items.read();
      if (!list.length) return flash(msg, "Write at least one feature", false);
      const body2 = { items: list, target: target.value };
      if (target.value === "idea") body2.from_step = fromStep.value || null;
      else { body2.analyse = analyse.checked; if (analyse.checked) body2.models = reqChooser.read(); }
      const r = await api(`/projects/${project.id}/features`, { method: "POST", body: body2 });
      flash(msg, r.requirements.length ? `${r.requirements.join(", ")} ${T("created")}${r.started.length ? `; ${T("analysing")} ${r.started.length}` : ""}.` : "Added; the idea analysis is running with them.");
      setTimeout(() => renderIdea(body), 600);
    } catch (err) { flash(msg, err.message, false); }
  };
  const list = additions.length ? h("table", {}, h("thead", {}, h("tr", {}, ...["Feature", "Priority", "Status", ""].map((x) => h("th", {}, x)))),
    h("tbody", {}, ...additions.map((a) => h("tr", {},
      h("td", { dir: "auto" }, h("strong", {}, a.title), h("div", { class: "muted small" }, a.description)), h("td", {}, a.priority),
      h("td", {}, a.requirement ? h("button", { class: "link", onclick: () => openProject(state.project, "requirements") }, `Requirement ${a.requirement}`)
        : h("span", { class: "muted" }, "In the idea analysis; becomes a requirement when you approve")),
      h("td", {}, a.requirement ? null : h("button", { class: "ghost small", "data-perm": "requirements.edit", onclick: async () => {
        try { await api(`/projects/${project.id}/features/${a.id}`, { method: "DELETE" }); renderIdea(body); } catch (err) { flash(msg, err.message, false); } } }, "Remove")))))) : null;
  return h("details", { class: "card", open: additions.length > 0 },
    h("summary", {}, h("strong", {}, `Add features or requirements${additions.length ? ` (${additions.length})` : ""}`)),
    h("p", { class: "muted" }, "Add what the analysis is missing. Either the idea agents re-analyse with it (from the step you choose) and it becomes a requirement card when you approve, or the requirement card is created now and, if you want, analysed by the requirement agents right away."),
    list, h("div", { class: "stack", "data-perm": "requirements.edit" }, items.element,
      h("div", { class: "row" }, h("label", {}, "What to do with them", target)),
      ideaOpts, reqOpts, msg, h("div", { class: "row" }, h("button", { onclick: add }, "Add"))));
}

function renderJourney(j) {
  const names = Object.fromEntries(j.screens.map((s) => [s.ref, s.name]));
  return h("div", {}, h("h3", {}, "User journey: entry points, screens and flows"),
    h("h4", {}, "Entry points"), h("ul", {}, ...j.entry_points.map((e) => h("li", { dir: "auto" }, `${e.name} (${e.who}) → ${e.lands_on} ${names[e.lands_on] || ""}`))),
    h("h4", {}, "Initial screens"), h("table", {}, h("thead", {}, h("tr", {}, ...["Screen", "Purpose", "Key elements", "First run"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...j.screens.map((s) => h("tr", { dir: "auto" }, h("td", {}, h("strong", {}, `${s.ref} `), s.name), h("td", {}, s.purpose),
        h("td", {}, s.key_elements.join("; ")), h("td", {}, s.first_run ? "✓" : ""))))),
    h("h4", {}, "Flows"), ...j.flows.map((f) => h("div", { class: "flow", dir: "auto" }, h("strong", {}, f.name), h("span", { class: "muted" }, ` — ${f.persona}: ${f.goal}`),
      h("ol", {}, ...f.steps.map((st) => h("li", {}, h("span", { class: "chip" }, `${st.screen_ref} ${names[st.screen_ref] || ""}`), ` ${st.action} → ${st.result}`))))),
    h("h4", {}, "First-run experience"), h("ol", { dir: "auto" }, ...j.first_run_experience.map((x) => h("li", {}, x))),
    h("p", { dir: "auto" }, h("strong", {}, "Navigation: "), j.navigation),
    j.open_ux_questions.length ? h("div", {}, h("h4", {}, "UX questions"), h("ul", { dir: "auto" }, ...j.open_ux_questions.map((q) => h("li", {}, q)))) : null);
}

const BRIEF_LABELS = { description: "The idea", problem: "Problem", target_users: "Target users", goals: "Goals",
  constraints: "Constraints", success_metrics: "Success metrics", notes: "Notes" };

function renderProposedBrief(changes) {
  const show = (v) => Array.isArray(v) ? (v.length ? h("ul", {}, ...v.map((i) => h("li", {}, i))) : h("span", { class: "muted" }, "empty"))
    : (v ? h("div", { class: "pre-line" }, v) : h("span", { class: "muted" }, "empty"));
  return h("div", { class: "card" }, h("h3", {}, "Proposed brief"),
    h("p", { class: "muted" }, "The Product Strategist rewrote the brief to match the analysis and your answers. When you approve, these fields replace the current ones (you can untick this below)."),
    h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Field"), h("th", {}, "Now"), h("th", {}, "Proposed"))),
      h("tbody", {}, ...Object.entries(changes).map(([field, c]) => h("tr", {},
        h("td", {}, h("strong", {}, BRIEF_LABELS[field] || field)), h("td", { class: "muted", dir: "auto" }, show(c.current)), h("td", { dir: "auto" }, show(c.proposed)))))));
}

function renderAnswerHistory(answers) {
  return h("details", { class: "card" }, h("summary", {}, `Your answers so far (${answers.length})`),
    h("dl", { class: "qa" }, ...answers.flatMap((a) => [h("dt", { dir: "auto" }, a.question), h("dd", { class: "pre-line", dir: "auto" }, a.answer)])));
}

// The agents' questions, answered in place (suggested answers as choices, plus your own words); the answers go
// back to the agents, which analyse again. `saveAnswers` lets a decision keep what was typed.
// The questions in one tab per agent (Product Owner, Business Analyst, ...), each tab with its answered count.
function questionTabs(run, fields) {
  if (!fields.length) return null;
  const order = [...new Set(fields.map((f) => f.q.asked_by))];
  const simulated = (key) => (run.steps || []).find((st) => st.agent_key === key)?.simulated;
  const block = ({ q, box, choices }) => h("div", { class: "question" },
    h("span", { dir: "auto" }, q.question,
      simulated(q.asked_by) ? h("span", { class: "chip sim-chip", title: T("Asked by a simulated agent: a template question, not a real analysis") }, T("simulated")) : null),
    choices.length ? h("div", { class: "choices" }, h("span", { class: "muted small" }, q.multiple ? "Choose one or more" : "Choose one"), ...choices.map((c) => c.el)) : null, box);
  const panels = Object.fromEntries(order.map((key) => [key, h("div", { class: "q-panel", role: "tabpanel" }, ...fields.filter((f) => f.q.asked_by === key).map(block))]));
  const answered = (key) => fields.filter((f) => f.q.asked_by === key && (f.box.value.trim() || f.choices.some((c) => c.input.checked))).length;
  const tabs = order.map((key) => h("button", { type: "button", role: "tab", class: `q-tab a-${key}`, onclick: () => show(key) }));
  const label = () => order.forEach((key, i) => tabs[i].replaceChildren(h("span", { class: "dot" }), ` ${T(AGENT_NAMES[key] || key)} `,
    h("span", { class: "chip" }, `${answered(key)}/${fields.filter((f) => f.q.asked_by === key).length}`)));
  const show = (key) => { order.forEach((k, i) => { panels[k].hidden = k !== key; tabs[i].setAttribute("aria-selected", String(k === key)); }); };
  const wrap = h("div", { class: "q-tabs" }, h("div", { class: "tabs", role: "tablist" }, ...tabs), ...Object.values(panels));
  wrap.addEventListener("input", label); wrap.addEventListener("change", label);
  label(); show(order[0]);
  return wrap;
}

function renderQuestions(run, onDone) {
  const qs = run.questions || [];
  const msg = h("p", { role: "status" });
  const fields = qs.map((q, n) => {
    const choices = (q.options || []).map((o) => {
      const input = h("input", { type: q.multiple ? "checkbox" : "radio", name: `q${n}`, value: o, style: "width:auto" });
      input.checked = (q.selected || []).includes(o);
      return { o, input, el: h("label", { class: "choice", dir: "auto" }, input, o) };
    });
    const box = h("textarea", { rows: "2", dir: "auto", "aria-label": q.question,
      placeholder: choices.length ? "Add your own words (optional)" : "Your answer (leave empty to skip)" });
    box.value = q.note ?? (q.selected?.length ? "" : q.answer || "");
    return { q, box, choices };
  });
  const extraQ = h("input", { placeholder: "Add a point of your own (optional)", "aria-label": "Your own point", dir: "auto" });
  const extraA = h("textarea", { rows: "2", placeholder: "What the agents should know about it", "aria-label": "Your own point, details", dir: "auto" });
  const comment = h("textarea", { rows: "2", placeholder: "Anything else for the agents (optional)", "aria-label": "Comment for the agents", dir: "auto" });
  const collect = () => {
    const answers = fields.map(({ q, box, choices }) => ({ question: q.question, answer: box.value.trim(),
      selected: choices.filter((c) => c.input.checked).map((c) => c.o) })).filter((a) => a.answer || a.selected.length);
    if (extraQ.value.trim() && extraA.value.trim()) answers.push({ question: extraQ.value.trim(), answer: extraA.value.trim(), added: true });
    return answers;
  };
  const post = (saveOnly) => api(`/approvals/${run.approval_id}/answers`, { method: "POST", body: { answers: collect(), comment: comment.value || null, save_only: saveOnly } });
  const send = (saveOnly) => async () => {
    try {
      const result = await post(saveOnly);
      if (saveOnly) flash(msg, `${result.saved} answer(s) saved. Send them when you are ready.`); else onDone(result);
    } catch (err) { flash(msg, err.message, false); }
  };
  const card = h("div", { class: "card questions", "data-perm": "approvals.decide" },
    h("h3", {}, qs.length ? `Questions from the agents (${qs.length})` : "Questions from the agents"),
    h("p", { class: "muted" }, qs.length ? "Pick a suggested answer or write your own. Saved answers are kept with the analysis whatever you decide, and every answer is passed to later rounds, so the agents will not ask it again." : "The agents have no open questions. You can still add a point of your own."),
    questionTabs(run, fields),
    h("details", {}, h("summary", {}, "Add your own point"), extraQ, extraA), comment, msg,
    run.answers.length ? renderAnswerHistory(run.answers) : null,
    h("div", { class: "row" }, h("button", { onclick: send(false) }, "Send answers and continue the analysis"),
      h("button", { class: "secondary", onclick: send(true) }, "Save answers")));
  card.saveAnswers = async () => { if (collect().length) await post(true); };
  return card;
}

function renderIdeaResults(out, data, run) {
  const s = out.product_strategist, m = out.market_researcher, i = out.idea_analyst;
  const contributions = h("div", { class: "impact" }, ...run.steps.map((step) => h("div", { class: `impact-row a-${step.agent_key}` },
    h("div", { class: "impact-who" }, h("strong", {}, step.display_name), h("div", { class: "meta" }, modelText(step.model, step.simulated ? " (simulated)" : ""))),
    h("div", {}, ...(data.contributions[step.agent_key] || []).filter((c) => c.count).map((c) => h("span", { class: "count" }, h("b", {}, c.count), ` ${c.label}`))))));
  return h("div", { class: "card" },
    h("div", { class: `recommendation ${RECOMMENDATION_CLASS[s.recommendation]}` },
      h("strong", {}, `Recommendation: ${s.recommendation.toUpperCase()}`), h("p", {}, s.recommendation_rationale),
      h("p", {}, h("strong", {}, `Originality: ${m.originality}`), " — ", m.originality_rationale)),
    run.report_id ? h("button", { class: "secondary", onclick: () => showText("Idea analysis report", `/reports/${run.report_id}`) }, "Open the full report") : null,
    h("h3", {}, "What each agent contributed"), contributions,
    h("h3", {}, `Brief clarity: ${i.clarity_score}/5`), i.clarity_gaps.length ? h("ul", {}, ...i.clarity_gaps.map((g) => h("li", {}, g))) : null,
    h("h3", {}, "Similar ideas"),
    m.similar_ideas.length ? h("table", {}, h("thead", {}, h("tr", {}, ...["Name", "Kind", "Similar", "Different", "Lessons"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...m.similar_ideas.map((x) => h("tr", {},
        h("td", {}, x.url ? h("a", { href: x.url, target: "_blank", rel: "noopener noreferrer" }, x.name) : x.name),
        h("td", {}, x.kind.replace(/_/g, " ")), h("td", {}, x.similarities.join("; ")), h("td", {}, x.differences.join("; ")), h("td", {}, x.lessons.join("; ")))))) : h("p", { class: "muted" }, "None found."),
    h("h3", {}, "Vision"), h("p", {}, s.vision),
    out.experience_designer ? renderJourney(out.experience_designer) : null,
    h("h3", {}, "Proposed first requirements"), h("table", {}, h("tbody", {}, ...s.initial_features.map((f) => h("tr", {},
      h("td", {}, h("strong", {}, f.title), h("div", { class: "muted" }, f.description)), h("td", {}, f.priority), h("td", { class: "muted" }, f.rationale))))),
    run.status === "awaiting_approval" || !i.questions.length ? null : h("h3", {}, "Questions the agents asked"),
    run.status === "awaiting_approval" || !i.questions.length ? null : h("ul", { dir: "auto" }, ...run.questions.filter((q) => q.asked_by === "idea_analyst").map((q) =>
      h("li", {}, q.question, q.answer ? h("div", { class: "ok small" }, `Your answer: ${q.answer}`) : (q.options.length ? h("div", { class: "muted small" }, q.options.join(" / ")) : null)))));
}

// --- requirements ---------------------------------------------------------------------------------
async function renderRequirements(body) {
  const view = state.view;
  const byKey = (a, b) => Number(a.key.split("-")[1]) - Number(b.key.split("-")[1]);
  const [reqs, project] = await Promise.all([api(`/projects/${state.project.id}/requirements`).then((r) => r.sort(byKey)),
                                            api(`/projects/${state.project.id}`)]);
  state.project = project;
  if (view !== state.view) return;
  if (state.requirement && !state.requirement.id) {  // opened from the address: R-n
    state.requirement = reqs.find((r) => r.key === state.requirement.key) || null;
    if (!state.requirement) setParams({ req: null });
  }
  const list = h("div", {});
  // search and filters (kept in the address: ?q=&status=&priority=)
  const params = new URLSearchParams(location.search);
  const search = h("input", { type: "search", placeholder: T("Search requirements: key, title or description"), "aria-label": T("Search requirements"), value: params.get("q") || "", dir: "auto" });
  const STATUSES = [["", "All statuses"], ["not_analyzed", "not analyzed"], ["pending", "pending"], ["analyzing", "in progress"], ["awaiting_approval", "awaiting approval"],
                    ["approved", "approved"], ["rejected", "rejected"], ["failed", "failed"], ["cancelled", "cancelled"]];
  const statusSel = h("select", { "aria-label": T("Analysis status") }, ...STATUSES.map(([v, label]) => h("option", { value: v }, T(label))));
  const prioSel = h("select", { "aria-label": T("Priority") }, h("option", { value: "" }, T("All priorities")), ...["critical", "high", "medium", "low"].map((p) => h("option", { value: p }, T(p))));
  statusSel.value = params.get("status") || ""; prioSel.value = params.get("priority") || "";
  const count = h("span", { class: "muted small", role: "status" });
  let latest = reqs;
  const matches = (r) => {
    const q = search.value.trim().toLowerCase();
    return (!q || `${r.key} ${r.title} ${r.description || ""}`.toLowerCase().includes(q))
      && (!statusSel.value || r.analysis_status === statusSel.value) && (!prioSel.value || r.priority === prioSel.value);
  };
  const fill = (items) => {
    latest = items;
    const shown = items.filter(matches);
    const filtered = shown.length !== items.length;
    count.textContent = filtered ? `${shown.length} ${T("of")} ${items.length}` : `${items.length} ${T("requirements")}`;
    list.replaceChildren(...[queueBar(items, refreshList), ...shown.map((r) => requirementListCard(r, body, refreshList)),
      filtered && !shown.length ? h("p", { class: "muted" }, T("No requirement matches the search and filters.")) : null].filter(Boolean));
  };
  const refilter = () => { setParams({ q: search.value.trim() || null, status: statusSel.value || null, priority: prioSel.value || null }); fill(latest); };
  search.addEventListener("input", refilter); statusSel.addEventListener("change", refilter); prioSel.addEventListener("change", refilter);
  const clear = h("button", { type: "button", class: "ghost small", onclick: () => { search.value = ""; statusSel.value = ""; prioSel.value = ""; refilter(); } }, "Clear");
  const filters = h("div", { class: "req-filters" }, search, h("div", { class: "row wrap" }, statusSel, prioSel, clear, count));
  const refreshList = async () => {
    if (view !== state.view || !list.isConnected) return;
    const items = (await api(`/projects/${state.project.id}/requirements`)).sort(byKey);
    if (view !== state.view) return;
    fill(items);
    if (items.some(isQueued)) poll(refreshList, 2500);
  };
  fill(reqs);
  if (reqs.some(isQueued)) poll(refreshList, 2500);
  const msg = h("p", { class: "error", role: "alert" });
  const form = renderNewRequirements(body);
  const analyseCard = renderAnalyseMany(reqs, body);
  const detail = h("div", {});
  const gate = state.catalog && !ideaPassed(state.project) ? h("div", { class: "banner" },
    "Analyse and approve the project idea first (or skip it) before analysing requirements. ",
    h("button", { class: "ghost", onclick: () => openProject(state.project, "idea") }, "Go to the Idea tab")) : null;
  body.replaceChildren(...[gate, h("div", { class: "grid2" }, h("div", {}, filters, list, analyseCard, renderAnalysisSettings(body), form), detail)].filter(Boolean));
  if (state.requirement) renderRequirement(detail);
  else detail.append(h("p", { class: "muted" }, "Select a requirement to analyse it."));
}

// --- requirement cards: queue state, stop, and the finished result ------------------------------------------------
const isQueued = (r) => ["pending", "analyzing"].includes(r.analysis_status);

function queueBar(reqs, refresh) {
  const running = reqs.find((r) => r.analysis_status === "analyzing");
  const pending = reqs.filter((r) => r.analysis_status === "pending");
  if (!running && !pending.length) return null;
  const msg = h("span", { class: "small", role: "status" });
  return h("div", { class: "queue-bar" }, h("span", { class: "live-dot" }),
    h("span", {}, running ? `${T("Analysing")} ${running.key}` : T("Starting…"), pending.length ? ` · ${pending.length} ${T("pending")}` : ""),
    h("button", { class: "danger small", "data-perm": "agents.run", onclick: async () => {
      if (!confirm(T("Stop the whole analysis? Pending requirements are cancelled and the one in progress is stopped."))) return;
      try { const r = await api(`/projects/${state.project.id}/requirements/analysis/stop`, { method: "POST" });
        flash(msg, `${T("Cancelled")}: ${r.cancelled.join(", ") || "–"} · ${T("Stopping")}: ${r.stopping.join(", ") || "–"}`); refresh(); }
      catch (err) { flash(msg, err.message, false); } } }, "Stop all"), msg);
}

function requirementListCard(r, body, refresh) {
  const a = r.analysis || {};
  const res = a.result;
  const open = () => { state.requirement = r; setParams({ req: r.key }); clearTimers(); renderRequirements(body); };
  const stop = isQueued(r) && a.workflow_run_id ? h("button", { class: "ghost small stop-one", "data-perm": "agents.run",
    title: r.analysis_status === "pending" ? T("Cancel this analysis before it starts") : T("Stop this analysis"),
    onclick: async (ev) => { ev.stopPropagation();
      try { await api(`/workflow-runs/${a.workflow_run_id}/stop`, { method: "POST" }); refresh(); } catch (err) { alert(err.message); } } },
    r.analysis_status === "pending" ? "Cancel" : "Stop") : null;
  const status = r.analysis_status === "pending" ? h("span", { class: "status pending" }, `${T("pending")}${a.position ? ` · #${a.position}` : ""}`)
    : r.analysis_status === "analyzing" ? h("span", { class: "status analyzing" }, `${T("in progress")}${a.agent ? ` · ${T(a.agent)}` : ""} (${a.steps_done || 0}/${a.steps || 6})`)
    : statusBadge(r.analysis_status);
  return h("div", { class: `req req-${r.analysis_status}`, role: "button", tabindex: "0", "aria-current": String(state.requirement?.id === r.id),
    onclick: open, onkeydown: (e) => { if (e.key === "Enter") open(); } },
    h("div", { class: "row" }, h("strong", {}, r.key), h("span", { class: `chip prio-${r.priority}` }, r.priority), status, h("span", { style: "flex:1" }), stop),
    h("div", { dir: "auto" }, r.title),
    r.analysis_status === "analyzing" ? h("div", { class: "progress" }, h("span", { style: `width:${Math.round(100 * (a.steps_done || 0) / (a.steps || 6))}%` })) : null,
    a.error && ["failed", "not_analyzed", "rejected"].includes(r.analysis_status) ? h("div", { class: "small error", dir: "auto" }, a.error) : null,
    res ? h("div", { class: "req-result" },
      h("div", { class: "small" }, [[res.features, "features"], [res.stories, "stories"], [res.tasks, "tasks"], [res.points, "points"]]
        .filter(([n]) => n !== undefined).map(([n, label]) => `${n} ${T(label)}`).join(" · ")),
      res.summary ? h("div", { class: "small muted clamp", dir: "auto" }, res.summary) : null,
      h("div", { class: "small" }, res.open_questions || res.gaps ? h("span", { class: "warn" }, `${res.open_questions} ${T("open questions")} · ${res.gaps} ${T("gaps")}`) : h("span", { class: "ok" }, T("No open questions")),
        res.seconds !== null ? ` · ${duration(res.seconds)}` : "", res.tokens ? ` · ${num(res.tokens)} ${T("tokens")}` : ""),
      res.models.length ? h("div", { class: "small" }, ...res.models.flatMap((m, i) => [i ? ", " : "", modelText(m)])) : null) : null,
    producedBlock(r));
}

// What the requirement's analysis produced: its epics, and (opened) their stories and tasks, each linked to its details.
function producedBlock(r) {
  const p = r.produced;
  if (!p || !p.epics.length) return null;
  const draft = p.epics.every((e) => e.status === "draft");
  const tasksDone = p.tasks ? ` (${p.done} ${T("done")})` : "";
  const block = h("details", { class: "req-produced", onclick: (ev) => ev.stopPropagation(), onkeydown: (ev) => ev.stopPropagation() },
    h("summary", { class: "small" },
      h("span", {}, `${draft ? T("Proposed by the analysis (draft)") : T("Produced by the analysis")}: `),
      ...p.epics.flatMap((e, i) => [i ? " " : "", h("span", { class: `chip epic-chip status-${e.status}` }, itemLink(e.key, `${e.key}`))]),
      h("span", { class: "muted" }, ` · ${p.stories} ${T("stories")} · ${p.tasks} ${T("tasks")}${tasksDone}`)),
    h("ul", { class: "produced-tree" }, ...p.epics.map((e) => h("li", {},
      h("span", { class: "chip epic-chip" }, T("Epic")), " ", itemLink(e.key), " ", h("span", { dir: "auto" }, itemLink(e.key, e.title)), " ", statusBadge(e.status),
      e.stories.length ? h("ul", {}, ...e.stories.map((s) => h("li", {},
        h("span", { class: "chip story-chip" }, T("Story")), " ", itemLink(s.key), " ", h("span", { dir: "auto" }, itemLink(s.key, s.title)),
        s.tasks.length ? h("div", { class: "produced-tasks" }, ...s.tasks.map((t) => h("span", { class: `produced-task status-${t.status}`, title: `${t.title} · ${T(t.status.replace(/_/g, " "))}` },
          itemLink(t.key), " ", h("span", { class: "muted" }, T(t.status.replace(/_/g, " ")))))) : null))) : null))));
  return block;
}

// Rows of new requirements (or features), added with "+ Add another"; returns {element, read}.
function itemRows(label) {
  const rows = h("div", { class: "item-rows" });
  const addRow = () => {
    const row = h("div", { class: "item-row stack" },
      h("input", { placeholder: `${label} title`, "aria-label": "Title", dir: "auto", class: "item-title" }),
      h("textarea", { rows: "2", placeholder: "What it should do, for whom, and why", "aria-label": "Description", dir: "auto", class: "item-desc" }),
      h("div", { class: "row" }, h("select", { "aria-label": "Priority", class: "item-priority" }, ...["medium", "high", "critical", "low"].map((p) => h("option", { value: p }, p))),
        h("button", { type: "button", class: "ghost small", onclick: () => { if (rows.children.length > 1) row.remove(); } }, "Remove")));
    rows.append(row);
  };
  addRow();
  const read = () => [...rows.children].map((r) => ({ title: r.querySelector(".item-title").value.trim(), description: r.querySelector(".item-desc").value.trim(),
    priority: r.querySelector(".item-priority").value })).filter((i) => i.title || i.description);
  return { element: h("div", {}, rows, h("button", { type: "button", class: "ghost", onclick: addRow }, "+ Add another")), read };
}

function renderNewRequirements(body) {
  const msg = h("p", { role: "status" });
  const items = itemRows("Requirement");
  const analyse = h("input", { type: "checkbox", style: "width:auto" });
  const chooser = modelChooser(PIPELINE);
  const models = h("div", { hidden: true }, chooser.element);
  analyse.addEventListener("change", () => { models.hidden = !analyse.checked; });
  return h("div", { class: "card stack", "data-perm": "requirements.edit" }, h("h2", {}, "New requirements"),
    h("p", { class: "muted small" }, "Add one or several; they can all be analysed in one go."), items.element,
    h("label", { class: "row" }, analyse, "Analyse them right away"), models, msg,
    h("button", { onclick: async () => {
      const list = items.read();
      if (!list.length) return flash(msg, "Write at least one requirement", false);
      try {
        const r = await api(`/projects/${state.project.id}/requirements/bulk`, { method: "POST", body: { items: list, analyse: analyse.checked, models: analyse.checked ? chooser.read() : null } });
        flash(msg, `${r.created.join(", ")} added${r.started.length ? `; analysing ${r.started.length}` : ""}.`);
        setTimeout(() => renderRequirements(body), 500);
      } catch (err) { flash(msg, err.message, false); }
    } }, "Add requirements"));
}

// Analyse several requirements at once, with one choice of models and effort.
function renderAnalyseMany(reqs, body) {
  const open = (r) => ["not_analyzed", "failed", "rejected"].includes(r.analysis_status);
  const candidates = reqs.filter((r) => r.analysis_status !== "approved");
  if (!candidates.length) return null;
  const msg = h("p", { role: "status" });
  const boxes = candidates.map((r) => { const c = h("input", { type: "checkbox", style: "width:auto", value: r.key });
    c.checked = open(r); c.disabled = ["pending", "analyzing", "awaiting_approval"].includes(r.analysis_status); return { r, c }; });
  const chooser = modelChooser(PIPELINE);
  const count = h("span", {});
  const refresh = () => { count.textContent = String(boxes.filter((b) => b.c.checked).length); };
  boxes.forEach((b) => b.c.addEventListener("change", refresh)); refresh();
  return h("details", { class: "card", open: boxes.some((b) => b.c.checked), "data-perm": "agents.run" },
    h("summary", {}, h("strong", {}, "Analyse requirements"), h("span", { class: "muted" }, ` · ${reqs.filter(open).length} ${T("not analysed yet")}`)),
    h("div", { class: "pick-list" }, ...boxes.map(({ r, c }) => h("label", { class: "row", dir: "auto" }, c, h("strong", {}, r.key), ` ${r.title} `, statusBadge(r.analysis_status)))),
    chooser.element, msg,
    h("button", { onclick: async () => {
      const keys = boxes.filter((b) => b.c.checked).map((b) => b.r.key);
      if (!keys.length) return flash(msg, "Choose at least one requirement", false);
      try {
        const r = await api(`/projects/${state.project.id}/requirements/analyze`, { method: "POST", body: { keys, models: chooser.read() } });
        flash(msg, `${T("Analysing")}: ${r.started.map((x) => x.key).join(", ") || "–"}${r.skipped.length ? ` · ${T("skipped")}: ${r.skipped.map((x) => `${x.key} (${x.reason})`).join(", ")}` : ""}`);
        setTimeout(() => renderRequirements(body), 800);
      } catch (err) { flash(msg, err.message, false); }
    } }, "Analyse the selected requirements ", h("span", { class: "chip" }, count)));
}

// Choices grouped by type: simulation, non-interactive agents, local models, Claude API. What is not available is shown
// disabled with the reason, so the list doubles as a status of each type.
function modelOptions(includeInherit) {
  const c = state.catalog;
  const group = (label, children) => h("optgroup", { label: T(label) }, ...children);
  const off = (text) => h("option", { value: "", disabled: true }, T(text));
  const opts = [];
  if (includeInherit) opts.push(h("option", { value: "" }, "same as default"));
  opts.push(group("Simulation (free, no model is called)", c.cloud.map((m) => h("option", { value: `simulation|${m.model}`, class: `tier-${m.tier}` }, `${T("Simulated")} ${m.label}`))));
  const agents = c.agent_cli || { agents: [], reachable: false };
  opts.push(group("Non-interactive agents (your sign-in)", !agents.reachable ? [off(agents.error || "The agent bridge is not running")]
    : agents.agents.flatMap((a) => a.installed ? a.models.map((m) => h("option", { value: `agent_cli|${m.model}`, title: a.notes, class: m.tier ? `tier-${m.tier}` : null }, `${a.label} · ${T(m.label)}`))
      : [off(`${a.label}: ${T("not installed")}`)])));
  opts.push(group("Local models (Ollama)", c.local.reachable ? (c.local.models.length ? c.local.models.map((m) => h("option", { value: `ollama|${m}` }, `${T("Local")}: ${m}`))
    : [off("Ollama is running but has no models")]) : [off("Ollama is not reachable")]));
  opts.push(group("Claude API (pay per use)", c.cloud.map((m) => h("option", { value: `anthropic|${m.model}`, disabled: !c.cloud_configured, title: m.notes, class: `tier-${m.tier}` },
    m.label + (c.cloud_configured ? "" : ` (${T("needs an API key")})`)))));
  return opts;
}

function readChoice(select, effort) {
  if (!select.value) return null;
  const [provider, model] = select.value.split("|");
  const choice = { provider, model };
  if (effort && effort.value && (provider === "anthropic" || provider === "simulation" || (provider === "agent_cli" && model.startsWith("claude")))) choice.effort = effort.value;
  return choice;
}

// Haiku, Sonnet, Opus and Fable each have a colour, wherever a model is shown.
function modelTier(name) { const m = /(haiku|sonnet|opus|fable)/i.exec(name || ""); return m ? m[1].toLowerCase() : "other"; }
function modelBadge(model, effort, simulated) {
  if (!model) return h("span", { class: "muted" }, "not run yet");
  return h("span", { class: `model-badge tier-${modelTier(model)}` }, model, simulated ? ` (${T("simulated")})` : "",
    h("span", { class: "effort" }, ` · ${T("effort")} ${effort || T("default")}`));
}
// A model name in its model's colour (Haiku, Sonnet, Opus, Fable; others neutral).
function modelText(model, suffix = "") {
  return model ? h("span", { class: `model-text tier-${modelTier(model)}` }, model, suffix) : null;
}
// A select coloured like the chosen model.
function tintSelect(select) { const paint = () => { select.className = `tier-${modelTier(select.value)}`; }; select.addEventListener("change", paint); paint(); return select; }

function effortSelect() {
  return h("select", { "aria-label": "Effort" }, h("option", { value: "" }, "default effort"),
    ...state.catalog.efforts.map((e) => h("option", { value: e }, e)));
}

async function renderRequirement(root) {
  state.timers.forEach(clearTimeout); state.timers = [];
  const view = state.view;
  const r = state.requirement;
  const data = await api(`/projects/${state.project.id}/requirements/${r.key}/analysis`);
  if (view !== state.view) return;
  root.replaceChildren();
  const run = data.latest_run;
  root.append(h("div", { class: "row" }, h("h2", {}, `${r.key} · ${r.title}`), statusBadge(data.requirement.analysis_status),
    h("button", { class: "ghost", onclick: () => openGuide() }, "How does the analysis work?")));
  root.append(requirementEditor(r, root), ...(await requirementChanges(r, root)));
  if (view !== state.view) return;

  // Model choice (and agents to skip) before analysing
  const chooser = modelChooser(PIPELINE);
  const msg = h("p", { class: "error", role: "alert" });
  const status = data.requirement.analysis_status;
  const approved = status === "approved";
  const canAnalyse = ideaPassed(state.project) && !["analyzing", "pending", "awaiting_approval"].includes(status);
  const why = !ideaPassed(state.project) ? "The project idea must be approved or skipped first."
    : status === "awaiting_approval" ? "The analysis waits for your decision below: approve it, or request changes to analyse it again."
    : "The analysis is in progress; stop it to start again.";
  const change = h("textarea", { rows: "3", dir: "auto", placeholder: T("What should change (optional): new needs, corrections, things to drop…"), "aria-label": T("What should change") });
  root.append(h("div", { class: "card" }, h("h3", {}, approved ? "Re-analyse with the agent team" : "Analyse with the agent team"),
    approved ? h("p", { class: "muted small" }, T("Every agent analyses the requirement again. The approved epics, stories and tasks stay in force until you approve the new analysis; then the matching ones are updated in place (same keys, designs, links and sprint), new ones are added, and the ones no longer needed are retired (tasks not started are cancelled).")) : null,
    run ? change : null, chooser.element, msg,
    h("button", { disabled: !canAnalyse, "data-perm": "agents.run", onclick: async () => {
      if (approved && !confirm(T("Re-analyse this approved requirement with every agent? Its backlog changes only when you approve the new analysis."))) return;
      try {
        await api(`/projects/${state.project.id}/requirements/${r.key}/analyze`, { method: "POST",
          body: { models: chooser.read(), feedback: change.value.trim() || null } });
        renderRequirement(root);
      } catch (err) { flash(msg, err.message, false); }
    } }, approved ? "Re-analyse (all agents)" : run ? "Analyse again" : "Analyse"),
    canAnalyse ? null : h("span", { class: "muted" }, "  ", T(why))));

  if (!run) return;
  const again = () => { state.requirement = { ...state.requirement }; renderRequirement(root); };
  const pipe = renderPipeline(run, again);
  root.append(pipe, consoleView(run.id, ["queued", "running"].includes(run.status)));
  if (["queued", "running"].includes(run.status)) {  // only the pipeline updates; the console adds its lines itself
    livePipeline(pipe, async () => (await api(`/projects/${state.project.id}/requirements/${r.key}/analysis`)).latest_run, again, again);
    return;
  }
  if (run.status === "failed") {
    root.append(h("div", { class: "card" }, h("p", { class: "error" }, run.error),
      h("button", { "data-perm": "agents.run", onclick: async () => { await api(`/workflow-runs/${run.id}/resume`, { method: "POST" }); renderRequirement(root); } }, "Resume from the failed agent")));
  }
  if (run.status === "awaiting_approval") {
    const questions = run.questions.length ? renderQuestions(run, () => { refreshApprovalCount(); state.requirement = { ...state.requirement }; renderRequirement(root); }) : null;
    if (questions) root.append(questions);
    const override = run.revises_run_id ? await overridePlan(run) : null;
    if (view !== state.view) return;
    if (override) root.append(override.element);
    root.append(renderDecision(run, root, { beforeDecide: questions?.saveAnswers, extraBody: override ? () => ({ override_choices: override.choices() }) : null }));
  } else if (run.answers.length) root.append(renderAnswerHistory(run.answers));
  if (run.report_id) {
    root.append(h("div", { class: "row" }, h("button", { class: "secondary", onclick: () => showText("Analysis report", `/reports/${run.report_id}`) }, "Open analysis report")));
  }
  if (run.steps.some((s) => s.status === "succeeded")) root.append(await renderImpact(r));
  if (data.backlog.length) root.append(renderBacklog(data.backlog));
  const deliverables = run.report_id ? await renderDeliverables(r) : null;
  const history = await renderHistory(r);
  if (view !== state.view) return;
  root.append(...[deliverables, history].filter(Boolean));
}

// --- console: the terminal-style log of a run, followed live -------------------------------------------------
// One element per run, kept between re-renders (the views redraw every second while a run is going), with one
// polling loop that stops once the run has finished or the console is no longer on screen.
const consoles = {};
const CONSOLE_PREFIX = { command: "$ ", stderr: "", error: "✖ ", warn: "⚠ ", ok: "✔ " };

function consoleView(runId, live = false) {
  let c = consoles[runId];
  if (!c) {
    const pre = h("pre", { class: "console", dir: "ltr", tabindex: "0", "aria-label": "Console output" });
    const count = h("span", { class: "muted small" });
    const dot = h("span", { class: "live-dot", title: "Live" });
    const copy = h("button", { type: "button", class: "ghost small", onclick: async (ev) => { ev.preventDefault();
      try { await navigator.clipboard.writeText(c.lines.map((l) => `${new Date(l.at).toLocaleTimeString("en-GB")} ${l.task ? `${l.task} ` : ""}${l.agent_key ? `[${l.agent_key}] ` : ""}${CONSOLE_PREFIX[l.stream] || ""}${l.text}`).join("\n")); copy.textContent = T("Copied"); } catch { /* ignore */ } } }, "Copy");
    const latest = h("button", { type: "button", class: "ghost small", hidden: true, onclick: (ev) => { ev.preventDefault();
      c.follow = true; latest.hidden = true; c.pre.scrollTo({ top: 0, behavior: "smooth" }); } }, "↑ Latest");
    const chips = h("div", { class: "console-filter", hidden: true, role: "toolbar", "aria-label": T("Show the lines of") });
    // pause: new lines wait (counted) until resume; reading inside the console holds them too, until the pointer leaves
    const pause = h("button", { type: "button", class: "ghost small", "aria-pressed": "false",
      title: T("Stop adding new lines while you read; they wait and are added when you resume"),
      onclick: (ev) => { ev.preventDefault(); c.paused = !c.paused; consoleHold(c); } }, `⏸ ${T("Pause")}`);
    const waiting = h("span", { class: "chip console-waiting", hidden: true });
    const earlier = h("button", { type: "button", class: "ghost small console-earlier", hidden: true,
      onclick: (ev) => { ev.preventDefault(); consoleEarlier(runId); } }, `⤓ ${T("Earlier lines")}`);
    const el = h("details", { class: "card console-box" }, h("summary", {}, dot, h("strong", {}, "Console"), " ", count, " ", pause, " ", waiting, " ", copy, " ", latest), chips, pre, earlier);
    c = consoles[runId] = { el, pre, count, dot, latest, lines: [], last: 0, follow: true, polling: false, running: true, touched: false,
      chips, cards: {}, show: "current", current: null, pause, waiting, earlier, paused: false, reading: false, pending: [],
      first: null, complete: false };
    // reading: the pointer in the console, or the user scrolled it (keyboard focus counts too)
    const read = (on) => { c.reading = on; consoleHold(c); };
    pre.addEventListener("mouseenter", () => read(true));
    pre.addEventListener("mouseleave", () => read(false));
    pre.addEventListener("focusin", () => read(true));
    pre.addEventListener("focusout", () => read(false));
    pre.addEventListener("wheel", () => { if (!c.reading) read(true); }, { passive: true });
    pre.addEventListener("touchstart", () => read(true), { passive: true });
    pre.addEventListener("touchend", () => setTimeout(() => read(false), 4000), { passive: true });
    el.addEventListener("toggle", () => {
      if (c.settingOpen) return;  // our own change, not the user's
      localStorage.setItem("consoleOpen", el.open ? "1" : "0");
      if (el.open) c.pre.scrollTop = 0;  // (the newest lines are at the top)
    });
    pre.addEventListener("scroll", () => { if (!pre.isConnected) return; c.savedTop = pre.scrollTop;
      c.follow = pre.scrollTop <= 24; c.latest.hidden = c.follow; });
  }
  // collapsed unless the user opened a console before (the choice is remembered); never opened for them
  const wanted = localStorage.getItem("consoleOpen") === "1";
  if (c.el.open !== wanted) { c.settingOpen = true; c.el.open = wanted; setTimeout(() => { c.settingOpen = false; }, 0); }
  if (!c.polling && (c.running || !c.last)) consolePoll(runId);
  // moving the element resets its scroll: put it back (at the bottom when following the latest lines)
  requestAnimationFrame(() => { c.pre.scrollTop = c.follow ? 0 : (c.savedTop || 0); });
  return c.el;
}

// A sprint run's console with a label per card: "Current" (the default) shows only the card being worked on (the
// server says which: a card run with the sprint or on its own) and moves to the next card by itself; a card's label
// shows only its lines; "Sprint" the platform's own; "All" every line. The newest lines are at the top.
function consoleCard(c, l) {
  const key = l.task || "";
  if (!Object.keys(c.cards).length && c.pre.children.length) {  // (the lines before the first card are the sprint's)
    c.cards[""] = { lines: c.pre.querySelectorAll(".cl .ts").length, lastAt: 0 };
  }
  const card = c.cards[key] || (c.cards[key] = { lines: 0, lastAt: 0 });
  card.lines += 1; card.lastAt = Math.max(card.lastAt, new Date(l.at).getTime());
  if (key && !c.working) c.current = key;  // (without a card at work, the one that wrote last)
}

function consoleShows(c, task) {
  if (!Object.keys(c.cards).length || c.show === "all") return true;
  if (c.show === "current") return task === (c.current || "");
  return task === c.show;
}

function consoleFilter(c, show) {
  c.show = show;
  for (const row of c.pre.children) if (row.dataset) row.hidden = !consoleShows(c, row.dataset.task || "");
  consoleChips(c, c.running);
  c.pre.scrollTop = 0;
}

function consoleChips(c, running) {
  const newest = Math.max(0, ...Object.values(c.cards).map((x) => x.lastAt));
  const chip = (show, label, extra = null, title = "") => h("button", { type: "button", class: `chip-filter${c.show === show ? " on" : ""}`,
    title, "aria-pressed": String(c.show === show), onclick: (ev) => { ev.preventDefault(); consoleFilter(c, show); } }, extra, label);
  const keys = Object.keys(c.cards).filter(Boolean);
  c.chips.hidden = false;
  c.chips.replaceChildren(
    chip("current", `▶ ${T("Current")}${c.current ? `: ${c.current}` : ""}`, null, T("The card being worked on now; it moves to the next card by itself")),
    ...keys.map((k) => chip(k, ` ${k}`, running && c.cards[k].lastAt >= newest - 90_000 ? h("span", { class: "live-dot" }) : null,
      `${c.cards[k].lines} ${T("lines")}`)),
    c.cards[""] ? chip("", T("Sprint"), null, `${c.cards[""].lines} ${T("lines")}`) : null,
    chip("all", T("All")));
}

async function consolePoll(runId) {
  const c = consoles[runId];
  c.polling = true;
  try {
    const data = await api(`/workflow-runs/${runId}/console?after=${c.last}`);
    const fresh = data.lines.filter((l) => l.id > c.last);
    if (fresh.length) {
      c.last = fresh[fresh.length - 1].id;
      if (c.first == null) { c.first = fresh[0].id; c.earlier.hidden = fresh.length < 2000; }
    }
    if (c.paused || c.reading) c.pending.push(...fresh);  // (held: added when the user resumes or leaves)
    else consoleAdd(c, fresh);
    c.working = data.current || null;  // the card an agent works on now, from the server
    if (c.working) c.current = c.working;
    if (Object.keys(c.cards).length) {  // (the card in progress may have changed: show its lines only)
      for (const row of c.pre.children) if (row.dataset) row.hidden = !consoleShows(c, row.dataset.task || "");
      consoleChips(c, data.running);
    }
    c.running = data.running;
    consoleHold(c);
    c.count.textContent = `· ${c.lines.length} ${T("lines")}${data.running ? ` · ${T("running")}` : ""}`;
    c.dot.hidden = !data.running;
    if (!c.lines.length) c.pre.replaceChildren(h("div", { class: "cl info" }, T(data.running ? "Waiting for the first line…" : "No console lines for this run.")));
    else for (const row of [...c.pre.children]) if (row.classList.contains("info") && !row.querySelector(".ts")) row.remove();
    if (c.follow && !c.paused && !c.reading) c.pre.scrollTop = 0;
  } catch { /* the next view refresh retries */ }
  c.polling = false;
  if (c.running && c.el.isConnected) { c.polling = true; setTimeout(() => { c.polling = false; consolePoll(runId); }, 1000); }
}

function consoleRow(c, l) {
  const row = h("div", { class: `cl ${l.stream}`, "data-task": l.task || "" }, h("span", { class: "ts" }, new Date(l.at).toLocaleTimeString("en-GB")),
    l.task ? h("span", { class: "tk" }, l.task) : null,
    l.agent_key ? h("span", { class: `ag a-${l.agent_key}` }, AGENT_NAMES[l.agent_key] || l.agent_key) : null,
    h("span", { class: "tx", dir: "auto" }, `${CONSOLE_PREFIX[l.stream] || ""}${l.text}`));
  if (l.task || Object.keys(c.cards).length) consoleCard(c, l);
  row.hidden = !consoleShows(c, row.dataset.task);
  return row;
}

// new lines, oldest first: each goes on top (the newest line ends first)
function consoleAdd(c, lines) {
  for (const l of lines) { c.lines.push(l); c.pre.prepend(consoleRow(c, l)); }
}

// paused by the button or held while the user reads: new lines wait; released, they are added at once
function consoleHold(c) {
  const held = c.paused || c.reading;
  c.pause.textContent = c.paused ? `▶ ${T("Resume")}` : `⏸ ${T("Pause")}`;
  c.pause.setAttribute("aria-pressed", String(c.paused));
  c.el.classList.toggle("console-held", held);
  if (!held && c.pending.length) {
    const waiting = c.pending; c.pending = [];
    consoleAdd(c, waiting);
    if (Object.keys(c.cards).length) {
      for (const row of c.pre.children) if (row.dataset) row.hidden = !consoleShows(c, row.dataset.task || "");
      consoleChips(c, c.running);
    }
    c.count.textContent = `· ${c.lines.length} ${T("lines")}${c.running ? ` · ${T("running")}` : ""}`;
    if (c.follow) c.pre.scrollTop = 0;
  }
  c.waiting.hidden = !c.pending.length;
  c.waiting.textContent = c.pending.length ? `${c.paused ? "⏸" : "👁"} ${c.pending.length} ${T("new lines waiting")}` : "";
}

// the full log: the lines before the first one shown, 2000 at a time, added at the bottom (they are older)
async function consoleEarlier(runId) {
  const c = consoles[runId];
  if (c.first == null) return;
  c.earlier.disabled = true;
  try {
    const data = await api(`/workflow-runs/${runId}/console?before=${c.first}`);
    const older = data.lines;
    for (let i = older.length - 1; i >= 0; i -= 1) {  // (newest of them first, under what is shown)
      const l = older[i];
      c.lines.unshift(l);
      c.pre.append(consoleRow(c, l));
    }
    if (older.length) c.first = older[0].id;
    c.earlier.hidden = older.length < 2000;
    c.count.textContent = `· ${c.lines.length} ${T("lines")}${c.running ? ` · ${T("running")}` : ""}`;
  } catch (err) { alert(err.message); }
  c.earlier.disabled = false;
}

// While a run is going, refresh only its pipeline card (statuses, models, times, tokens) every few seconds; the
// console beside it keeps adding lines on its own. When the run settles, the whole view is drawn once.
function livePipeline(card, fetchRun, onChange, onSettled, basePath) {
  const view = state.view;
  let current = card;
  const tick = async () => {
    if (view !== state.view || !current.isConnected) return;
    let run;
    try { run = await fetchRun(); } catch { poll(tick, 3000); return; }
    if (view !== state.view || !current.isConnected) return;
    if (!run || !["queued", "running"].includes(run.status)) {  // redraw once, keeping where the user is on the page
      const scroller = document.scrollingElement, y = scroller.scrollTop;
      await onSettled();
      requestAnimationFrame(() => { scroller.scrollTop = y; });
      return;
    }
    const next = renderPipeline(run, onChange, basePath);
    current.replaceWith(next);
    current = next;
    poll(tick, 2000);
  };
  poll(tick, 2000);
}

// "1 m 05 s"; in Arabic "1 د 05 ث" (Arabic units keep minutes before seconds in right-to-left text, where Latin
// units made the browser show them in the wrong order)
function duration(sec) {
  if (sec === null || sec === undefined) return null;
  const [m, s] = state.lang === "ar" ? ["د", "ث"] : ["m", "s"];
  if (sec < 60) return `${sec.toFixed(sec < 10 ? 1 : 0)} ${s}`;
  let mins = Math.floor(sec / 60), secs = Math.round(sec % 60);
  if (secs === 60) { mins += 1; secs = 0; }
  if (mins >= 60) return `${Math.floor(mins / 60)} ${state.lang === "ar" ? "س" : "h"} ${String(mins % 60).padStart(2, "0")} ${m}`;
  return `${mins} ${m} ${String(secs).padStart(2, "0")} ${s}`;
}

function renderPipeline(run, onChange, basePath) {
  const banner = run.steps.some((s) => s.simulated)
    ? h("p", { class: "banner" }, "Simulated run: answers were generated by the simulator to try the workflow. No model was called.") : null;
  const base = basePath || (run.requirement_id ? `/workflow-runs/${run.id}` : `/inception-runs/${run.id}`);
  const running = ["queued", "running"].includes(run.status);
  const msg = h("p", { role: "status" });
  // the agent to retry: the stopped or failed one, else the first that has not run
  const retryKey = run.status === "failed" ? (run.steps.find((s) => ["stopped", "failed"].includes(s.status)) || run.steps.find((s) => s.status === "pending"))?.agent_key : null;
  const stopButton = (s) => running && s.status === "running" ? h("button", { class: "danger small", "data-perm": "agents.run", disabled: run.stop_requested, onclick: async () => {
    try { await api(`/workflow-runs/${run.id}/stop`, { method: "POST" }); flash(msg, "Stopping… the finished agents' results are kept."); onChange && onChange(); } catch (err) { flash(msg, err.message, false); } } },
    run.stop_requested ? "Stopping…" : "Stop") : null;
  const retryBox = (s) => {
    if (s.agent_key !== retryKey) return null;
    const select = tintSelect(h("select", { "aria-label": `Model for ${AGENT_NAMES[s.agent_key] || s.agent_key}` }, ...modelOptions(false)));
    const current = run.models.agents?.[s.agent_key] || run.models.default || state.catalog.defaults[s.agent_key];
    if (current) { select.value = `${current.provider}|${current.model}`; select.dispatchEvent(new Event("change")); }
    const effort = effortSelect();
    if (current?.effort) effort.value = current.effort;
    return h("div", { class: "retry", "data-perm": "agents.run" }, h("div", { class: "small muted" }, "Retry from here with:"), select, effort,
      h("button", { class: "small", onclick: async () => {
        try { await api(`${base}/resume`, { method: "POST", body: { agent_key: s.agent_key, choice: readChoice(select, effort) } }); onChange && onChange(); }
        catch (err) { flash(msg, err.message, false); } } }, "Retry with this model"));
  };
  // requirement analyses: run one agent again on its own, keeping every other agent's output
  const canRerun = run.requirement_id && ["awaiting_approval", "failed", "cancelled", "approved"].includes(run.status);
  const rerunBox = (s) => {
    if (!canRerun || !["succeeded", "reused"].includes(s.status)) return null;
    const select = tintSelect(h("select", { "aria-label": `Model for ${AGENT_NAMES[s.agent_key] || s.agent_key}` }, ...modelOptions(false)));
    const current = run.models.agents?.[s.agent_key] || run.models.default || state.catalog.defaults[s.agent_key];
    if (current) { select.value = `${current.provider}|${current.model}`; select.dispatchEvent(new Event("change")); }
    const effort = effortSelect();
    if (current?.effort) effort.value = current.effort;
    return h("details", { class: "rerun", "data-perm": "agents.run" }, h("summary", { class: "small" }, "Rerun this agent only"),
      h("div", { class: "small muted" }, "The other agents keep their output; only this agent runs again."), select, effort,
      h("button", { class: "small secondary", onclick: async () => {
        const warn = run.status === "awaiting_approval" ? T("This replaces the analysis waiting for your decision (its draft backlog is discarded). Continue?")
          : run.status === "approved" ? T("The approved analysis and its tasks stay in force while this agent runs again. If you approve the new result, it replaces them: tasks that have not started are cancelled, started ones are kept. Continue?")
          : T("Run this agent again on its own?");
        if (!confirm(warn)) return;
        try { await api(`/workflow-runs/${run.id}/rerun-agent`, { method: "POST", body: { agent_key: s.agent_key, choice: readChoice(select, effort) } });
          state.requirement = { ...state.requirement }; onChange && onChange(); }
        catch (err) { flash(msg, err.message, false); } } }, "Rerun"));
  };
  return h("div", { class: "card" }, h("div", { class: "row" }, h("h3", {}, "Agents and models used"), statusBadge(run.status)),
    banner, run.feedback ? h("p", { class: "muted" }, `Re-analysis with your feedback: “${run.feedback}”`) : null,
    run.rerun_agent ? h("p", { class: "muted" }, `${T("Only this agent ran again")}: ${T(AGENT_NAMES[run.rerun_agent] || run.rerun_agent)}; ${T("the others' outputs were kept")}.`) : null,
    run.revises_run_id && run.status !== "approved" ? h("p", { class: "banner" }, T("Revision of an approved analysis: the approved tasks stay in force until you approve this one.")) : null,
    run.replaced ? h("p", { class: "muted small" }, `${T("Replaced the earlier analysis")}: `,
      ...[["updated", "updated in place"], ["kept", "kept as they were"], ["added", "added"], ["not_added", "not added"], ["superseded", "retired"], ["cancelled_tasks", "tasks cancelled"], ["kept_started_tasks", "started tasks kept"]]
        .filter(([k]) => run.replaced[k]?.length).flatMap(([k, label], i) => [i ? " · " : "", `${T(label)}: `, ...run.replaced[k].flatMap((key, j) => [j ? ", " : "", itemLink(key)])])) : null, msg,
    h("div", { class: "pipeline" }, ...run.steps.map((s) => h("div", { class: `agent a-${s.agent_key} ${s.status}` },
      h("h4", {}, s.display_name), statusBadge(s.status),
      h("div", { class: "meta" }, modelBadge(s.model, s.effort, s.simulated)),
      s.status === "skipped" ? h("div", { class: "meta skipped-note" }, s.earlier_output_from
        ? `⏭ ${T("Skipped: its output from an earlier analysis is used")} (${new Date(s.earlier_output_from).toLocaleString()})`
        : `⏭ ${T("Skipped for this analysis")} · ${T("no earlier output to use")}`) : null,
      s.attempts && s.status !== "skipped" ? h("div", { class: "meta" }, h("span", { class: "took", title: T("Time taken") }, `⏱ ${duration(s.duration_seconds) || "–"}`),
        ` · ${T("tokens")} ${num(s.input_tokens)} ${T("in")} / ${num(s.output_tokens)} ${T("out")} · ${T("attempts")} ${s.attempts}`) : null,
      s.skills.length ? h("div", {}, ...s.skills.map((k) => h("span", { class: "chip" }, k))) : null,
      s.warnings.length ? h("div", { class: "meta error" }, s.warnings.join("; ")) : null,
      s.error ? h("div", { class: "meta error" }, s.error) : null,
      h("div", { class: "row" }, s.agent_run_id ? h("button", { class: "ghost small", onclick: () => showAgentRun(s.agent_run_id) }, s.status === "skipped" ? "Earlier input and output" : "Input and output") : null, stopButton(s)),
      retryBox(s), rerunBox(s)))));
}

function renderDecision(run, root, options = {}) {
  const comment = h("textarea", { placeholder: "Comment (required to request changes; it also becomes feedback for the agents' skills)" });
  const msg = h("p", { class: "error", role: "alert" });
  const createReqs = h("input", { type: "checkbox", checked: true, style: "width:auto" });
  const applyBrief = h("input", { type: "checkbox", checked: true, style: "width:auto" });
  const decide = (decision) => async () => {
    try {
      const body = { decision, comment: comment.value || null };
      if (options.ideaStage) { body.create_requirements = createReqs.checked; body.apply_brief = applyBrief.checked; }
      if (options.extraBody && decision === "approve") Object.assign(body, options.extraBody());
      if (options.beforeDecide) await options.beforeDecide();  // keep the answers typed so far
      const result = await api(`/approvals/${run.approval_id}/decision`, { method: "POST", body });
      refreshApprovalCount();
      if (options.onDone) options.onDone(result); else { state.requirement = { ...state.requirement }; renderRequirement(root); }
    } catch (err) { flash(msg, err.message, false); }
  };
  return h("div", { class: "card", "data-perm": "approvals.decide" }, h("h3", {}, "Your decision"), comment,
    options.ideaStage ? h("label", { class: "row" }, createReqs, run.improvement ? "On approval, add the proposed requirements that do not exist yet" : "On approval, create the proposed requirements") : null,
    options.ideaStage && options.briefChanges ? h("label", { class: "row" }, applyBrief, "On approval, update the project brief with the proposed changes") : null, msg,
    h("div", { class: "row" }, h("button", { onclick: decide("approve") }, "Approve"),
      h("button", { class: "secondary", onclick: decide("request_changes") }, "Request changes"),
      h("button", { class: "danger", onclick: decide("reject") }, "Reject")));
}

// A re-analysis of an approved requirement waits for approval: what approving does to each approved epic, story and
// task, with its progress, and a choice per item (update or keep, retire or keep, add or not).
const OVERRIDE_CHOICES = { update: "Replace with the new content", keep: "Keep the current one", retire: "Retire it", add: "Add it", skip: "Do not add it" };
async function overridePlan(run) {
  let items;
  try { items = (await api(`/workflow-runs/${run.id}/override-plan`)).items; } catch (err) { return { element: h("p", { class: "error" }, err.message), choices: () => ({}) }; }
  if (!items.length) return null;
  const selects = {};
  const summary = h("div", { class: "row wrap override-summary" });
  const progressOf = (p) => !p ? null : h("span", { class: "row wrap override-progress" },
    statusBadge(p.status),
    p.sprint ? h("span", { class: "chip" }, `${T("Sprint")} ${p.sprint}`) : null,
    p.designs?.length ? h("span", { class: "chip", title: p.designs.join(", ") }, `🎨 ${p.designs.length} ${T("designs chosen")}`) : null,
    p.developed ? h("span", { class: "chip" }, `⚙ ${T("developed")}${p.commit ? ` · ${p.commit.slice(0, 7)}` : ""}`) : null,
    p.linked_inputs ? h("span", { class: "chip" }, `🔗 ${p.linked_inputs}`) : null,
    p.tasks_with_work?.length ? h("span", { class: "chip warn-chip" }, `${T("tasks with work")}: ${p.tasks_with_work.join(", ")}`) : null);
  const recount = () => {
    const counts = {};
    let risky = 0;
    for (const it of items) {
      const c = selects[it.id].value;
      counts[c] = (counts[c] || 0) + 1;
      const row = selects[it.id].closest("tr");
      const danger = it.old?.progress?.has_work && (c === "update" || c === "retire");
      row.classList.toggle("override-risk", danger);
      if (danger) risky += 1;
    }
    summary.replaceChildren(...Object.entries(counts).map(([c, n]) => h("span", { class: "chip" }, `${T(OVERRIDE_CHOICES[c])}: ${n}`)),
      ...(risky ? [h("span", { class: "chip warn-chip" }, `⚠ ${risky} ${T("items with progress will change")}`)] : []));
  };
  const setAll = (fn) => { items.forEach((it) => { const v = fn(it); if (v && it.options.includes(v)) selects[it.id].value = v; }); recount(); };
  const rows = items.map((it) => {
    const sel = h("select", { "aria-label": `${T("What to do with")} ${it.old?.key || it.new?.key}` }, ...it.options.map((o) => h("option", { value: o }, T(OVERRIDE_CHOICES[o]))));
    sel.value = it.default;
    sel.addEventListener("change", recount);
    selects[it.id] = sel;
    const depth = { epic: 0, story: 1, task: 2 }[it.kind];
    const current = it.old ? h("span", { class: "row wrap" }, h("span", { class: `chip ${it.kind}-chip` }, T({ epic: "Epic", story: "Story", task: "Task" }[it.kind])), itemLink(it.old.key), h("span", { dir: "auto" }, it.old.title)) : h("span", { class: "muted" }, T("(not in the backlog yet)"));
    const revised = it.situation === "removed" ? h("span", { class: "muted" }, T("No longer in the new analysis"))
      : h("span", { dir: "auto" }, it.situation === "new" ? h("span", { class: "chip new-chip" }, T("New")) : null, " ", it.new.title,
          it.new.contains?.length ? h("span", { class: "muted small" }, ` (+ ${it.new.contains.length} ${T("stories and tasks")})`) : null,
          it.situation === "matched" && it.new.title !== it.old.title ? h("span", { class: "muted small" }, ` · ${T("renamed")}`) : null);
    return h("tr", { class: `override-${it.situation}`, style: `--depth:${depth}` },
      h("td", { class: "override-item" }, current), h("td", {}, progressOf(it.old?.progress) || "–"), h("td", {}, revised), h("td", {}, sel));
  });
  const element = h("div", { class: "card override-card" },
    h("h3", {}, "What approving will change in the backlog"),
    h("p", { class: "muted small" }, T("Choose for each epic, story and task. Items with progress (started, in a sprint, with chosen designs or development) are kept by default; replacing them keeps their key, designs, links and sprint but changes what they say.")),
    summary,
    h("div", { class: "row wrap" }, h("button", { type: "button", class: "ghost small", onclick: () => setAll((it) => it.default) }, "Use the suggested choices"),
      h("button", { type: "button", class: "ghost small", onclick: () => setAll((it) => it.old?.progress?.has_work ? "keep" : null) }, "Keep everything with progress"),
      h("button", { type: "button", class: "ghost small", onclick: () => setAll((it) => ({ matched: "update", removed: "retire", new: "add" })[it.situation]) }, "Apply the new analysis to everything")),
    h("table", { class: "compact override-table" }, h("thead", {}, h("tr", {}, ...["Current", "Progress", "New analysis", "On approval"].map((x) => h("th", {}, T(x))))), h("tbody", {}, ...rows)));
  recount();
  return { element, choices: () => Object.fromEntries(items.map((it) => [it.id, selects[it.id].value])) };
}

const KIND_LABEL = { functional: "Functional", business: "Business rule", edge: "Edge case", ux: "UX" };

function renderBacklog(features) {
  const legend = h("div", { class: "legend" }, h("span", { class: "muted" }, "Each item shows the agent and model that produced it:"),
    ...PIPELINE.map((k) => h("span", { class: `by a-${k}` }, h("span", { class: "dot" }), AGENT_NAMES[k])));
  const featureSection = (f) => h("section", {},
    h("div", { class: "story-head" }, h("h3", {}, `${f.key} · ${f.title}`), byBadge(f.produced_by)),
    h("p", { class: "muted" }, f.business_value),
    ...f.stories.map(storyCard));
  return h("div", { class: "card" }, h("h3", {}, "Backlog produced by the analysis"), legend, ...features.map(featureSection));
}

function storyCard(s) {
  const head = h("div", { class: "story-head" },
    h("div", {}, h("strong", {}, `${s.key} · ${s.title}`),
      h("div", { class: "muted" }, `As ${s.as_a}, I want ${s.i_want}, so that ${s.so_that}.`)),
    byBadge(s.produced_by));
  const criteria = s.acceptance_criteria.map((c) => h("div", { class: "crit" },
    h("span", { class: "kind" }, KIND_LABEL[c.kind] || c.kind), h("span", { style: "flex:1" }, c.text), byBadge(c.produced_by)));
  return h("div", { class: "story" }, head, h("h3", {}, "Acceptance criteria"), ...criteria,
    uxDetails(s.ux_spec), testDetails(s.test_scenarios), h("h3", {}, "Tasks"), taskTable(s.tasks));
}

function uxDetails(ux) {
  if (!ux) return null;
  const line = (label, text) => h("p", {}, h("strong", {}, label), text);
  return h("details", {}, h("summary", {}, "UX specification ", byBadge(ux.produced_by)),
    line("Flow: ", ux.user_flow.join(" → ")),
    line("Screens: ", ux.screens.map((x) => x.name).join(", ")),
    line("States: ", ux.states.map((x) => `${T(x.state)}: ${x.behavior}`).join(" · ")),
    line("Accessibility: ", ux.accessibility.join(" · ")),
    line("Microcopy: ", ux.microcopy.map((x) => `${x.element} “${x.text}”`).join(" · ")));
}

function testDetails(tests) {
  const rows = tests.map((t) => h("div", { class: "crit" }, h("span", { class: "kind" }, t.type),
    h("span", { style: "flex:1" }, `${t.title}: ${t.expected_result}`), byBadge(t.produced_by)));
  return h("details", {}, h("summary", {}, `Test scenarios (${tests.length})`), ...rows);
}

function taskTable(tasks) {
  const brief = (t) => h("button", { class: "ghost",
    onclick: () => showText(`Task brief ${t.key}`, `/projects/${state.project.id}/tasks/${t.key}/brief`) }, "Brief");
  const row = (t) => h("tr", {}, h("td", {}, `${t.key} ${t.title}`), h("td", {}, taskType(t.type)), h("td", {}, t.estimate_points),
    h("td", {}, t.depends_on.join(", ") || "–"), h("td", {}, byBadge(t.produced_by)), h("td", {}, brief(t)));
  const header = h("thead", {}, h("tr", {}, ...["Task", "Type", "Pts", "Depends on", "By", ""].map((x) => h("th", {}, x))));
  return h("table", {}, header, h("tbody", {}, ...tasks.map(row)));
}

async function renderDeliverables(r) {
  const card = h("div", { class: "card" }, h("h3", {}, "Deliverables"));
  let options;
  try { options = await api(`/projects/${state.project.id}/requirements/${r.key}/deliverables/options?lang=${state.lang}`); }
  catch { return card; }
  const boxes = options.options.map((o) => ({ o, box: h("input", { type: "checkbox", checked: o.recommended, disabled: !o.available, style: "width:auto" }) }));
  const msg = h("p", { class: "error", role: "alert" });
  card.append(h("table", {}, h("tbody", {}, ...boxes.map(({ o, box }) => h("tr", {},
    h("td", {}, h("label", { class: "row" }, box, o.title)), h("td", { class: "muted" }, o.reason))))), msg,
    h("button", { "data-perm": "agents.run", onclick: async () => {
      const types = boxes.filter((b) => b.box.checked && b.o.available).map((b) => b.o.type);
      try { await api(`/projects/${state.project.id}/requirements/${r.key}/deliverables`, { method: "POST", body: { types } });
        renderRequirement($("#project-view .grid2 > div:last-child")); } catch (err) { flash(msg, err.message, false); }
    } }, "Generate selected"));
  const items = await api(`/projects/${state.project.id}/requirements/${r.key}/deliverables`);
  if (items.some((d) => ["queued", "generating"].includes(d.status))) poll(() => renderRequirement($("#project-view .grid2 > div:last-child")), 1500);
  if (items.length) {
    card.append(h("table", {}, h("thead", {}, h("tr", {}, ...["Deliverable", "Status", "Files", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...items.slice(0, 14).map((d) => h("tr", {}, h("td", {}, d.title), h("td", {}, statusBadge(d.status), d.error ? h("div", { class: "error" }, d.error) : null),
        h("td", {}, ...d.files.map((f) => h("button", { class: "ghost", onclick: () => download(`/deliverables/${d.id}/files/${encodeURIComponent(f.name)}`, f.name) }, f.name))),
        h("td", {}, d.status === "ready" ? h("button", { class: "secondary", onclick: () => download(`/deliverables/${d.id}/download`, `${d.type}.zip`) }, "ZIP") : null))))),
      h("button", { class: "secondary", onclick: () => download(`/projects/${state.project.id}/requirements/${r.key}/deliverables/bundle`, `${r.key}-deliverables.zip`) }, "Download all (ZIP)"));
  }
  return card;
}

async function renderHistory(r) {
  const history = await api(`/projects/${state.project.id}/requirements/${r.key}/history`);
  return h("details", { class: "card" }, h("summary", {}, `History (${history.timeline.length} runs)`),
    h("table", {}, h("thead", {}, h("tr", {}, ...["When", "Type", "Status", "Agents · models", "Tokens", "Decision"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...history.timeline.map((t) => h("tr", {}, h("td", {}, new Date(t.created_at).toLocaleString()),
        h("td", {}, t.type.replace(/_/g, " ")), h("td", {}, statusBadge(t.status)),
        h("td", {}, ...t.agent_runs.map((a) => h("button", { class: "ghost", onclick: () => showAgentRun(a.id) }, `${AGENT_NAMES[a.agent_key] || a.agent_key} · `, modelText(a.model)))),
        h("td", {}, `${t.input_tokens} / ${t.output_tokens}`),
        h("td", {}, t.decision ? `${t.decision.status.replace(/_/g, " ")}${t.decision.comment ? `: ${t.decision.comment}` : ""}` : "–"))))));
}

// --- detail panels ---------------------------------------------------------------------------------
function panel(title, ...content) {
  const view = $("#project-view");
  const old = $("#detail-panel");
  if (old?.dataset.design) setParams({ design: null, role: null });  // the design panel leaves the address with it
  old?.remove();
  const box = h("div", { id: "detail-panel", class: "card", tabindex: "-1" },
    h("div", { class: "row" }, h("h2", { style: "flex:1" }, title), h("button", { class: "ghost", onclick: () => { box.remove(); if (box.dataset.design) setParams({ design: null, role: null }); } }, "Close")), ...content);
  view.prepend(box); box.focus({ preventScroll: true }); box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  return box;
}

async function showText(title, path) { panel(title, h("pre", {}, await api(path))); }

async function showAgentRun(id) {
  const run = await api(`/agent-runs/${id}`);
  panel([`${AGENT_NAMES[run.agent_key] || run.agent_key} · `, modelText(run.model, run.provider === "simulation" ? " (simulated)" : "")],
    h("p", { class: "muted" }, `Status ${run.status} · ${run.attempts.length} attempt(s) · prompt ${run.prompt_version}` +
      (run.skills?.length ? "" : "")),
    ...run.attempts.map((a) => h("details", { open: a.attempt === run.attempts.length },
      h("summary", {}, `Attempt ${a.attempt} · `, modelText(a.model), ` · ${a.duration_ms ?? "–"} ms${a.problems.length ? " · needed repair" : ""}${a.error ? " · error" : ""}`),
      a.problems.length ? h("p", { class: "error" }, a.problems.join("; ")) : null,
      h("details", {}, h("summary", {}, "System prompt (role + skills)"), h("pre", {}, a.system_prompt)),
      a.execution ? renderExecution(a.execution) : null,
      h("details", {}, h("summary", {}, "Input"), h("pre", {}, a.user_message)),
      h("details", { open: true }, h("summary", {}, "Output"), h("pre", {}, a.parsed_output ? JSON.stringify(a.parsed_output, null, 2) : (a.raw_output || a.error || ""))))));
}

// Where an agent call ran: a process in the API container, an HTTP endpoint, or a terminal command on the host.
function renderExecution(e) {
  const rows = [["Where", e.where], ["Host", e.host && `${e.host}${e.user ? ` (user ${e.user})` : ""}`], ["Endpoint", e.endpoint],
    ["Agent bridge", e.bridge], ["Command", e.command_line], ["Program", e.binary], ["Standard input", e.stdin],
    ["Working folder", e.cwd && `${e.cwd} — ${e.workdir || ""}`], ["Files written there", e.files_written?.length ? e.files_written.join(", ") : null],
    ["Exit code", e.exit_code ?? null], ["Time", e.wall_ms ? `${e.wall_ms} ms` : null], ["Note", e.detail]].filter(([, v]) => v !== null && v !== undefined && v !== "");
  return h("details", { class: "execution" }, h("summary", {}, `Where it ran: ${e.where || e.kind}`),
    h("table", { class: "kv" }, h("tbody", {}, ...rows.map(([k, v]) => h("tr", {}, h("th", {}, k), h("td", {}, k === "Command" ? h("code", {}, v) : String(v)))))));
}

// --- files and storage -----------------------------------------------------------------------------
async function renderFiles(body) {
  const view = state.view;
  const data = await api(`/projects/${state.project.id}/storage`);
  if (view !== state.view) return;
  const pf = data.project_files;
  const msg = h("p", { role: "status" });
  const copy = (text) => h("button", { class: "ghost small", onclick: async () => { try { await navigator.clipboard.writeText(text); flash(msg, "Path copied"); } catch { flash(msg, text); } } }, "Copy path");
  const openFile = (path) => showText(path, `/projects/${state.project.id}/storage/file?path=${encodeURIComponent(path)}`);
  const groups = {};
  for (const f of pf.tree) { const top = f.path.includes("/") ? f.path.split("/").slice(0, f.path.startsWith("requirements/") || f.path.startsWith("tasks/") ? 3 : 2).join("/") : ""; (groups[top] ||= []).push(f); }
  const size = (n) => n > 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`;
  const filesCard = h("div", { class: "card" }, h("h2", {}, "Project folder"),
    h("p", { class: "muted" }, pf.note),
    pf.enabled ? h("div", {}, h("div", { class: "row" }, h("strong", {}, "On your machine:"), h("code", {}, pf.host_path || "(host path not configured)"), pf.host_path ? copy(pf.host_path) : null),
      h("div", { class: "row muted small" }, "Inside the API container: ", h("code", {}, pf.container_path))) : null,
    pf.enabled ? h("div", { class: "row" }, h("button", { class: "secondary", "data-perm": "project.edit", onclick: async () => {
      try { const r = await api(`/projects/${state.project.id}/storage/sync`, { method: "POST" }); flash(msg, `${r.files} files written`); renderFiles(body); } catch (err) { flash(msg, err.message, false); } } }, "Write the files now")) : null, msg,
    pf.tree.length ? h("div", { class: "file-tree" }, ...Object.entries(groups).map(([dir, files]) => h("details", { open: dir === "" || dir.startsWith("idea-analysis") && dir === Object.keys(groups).filter((d) => d.startsWith("idea-analysis")).pop() },
      h("summary", {}, dir || "(top level)", h("span", { class: "muted" }, ` · ${files.length} file(s)`)),
      h("ul", {}, ...files.map((f) => h("li", {}, h("button", { class: "link", onclick: () => openFile(f.path) }, dir ? f.path.slice(dir.length + 1) : f.path), h("span", { class: "muted small" }, ` ${size(f.size)}`))))))) : null);
  const place = (item) => item.container_path ? h("div", {}, h("code", {}, item.container_path), item.exists ? null : h("span", { class: "muted" }, " (not created yet)"),
    item.host_path ? h("div", { class: "muted small" }, "Host: ", h("code", {}, item.host_path), " (Docker volume, readable with sudo)") : null) : h("span", {}, item.stored_in);
  const table = (title, items) => h("div", { class: "card" }, h("h3", {}, title), h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "What"), h("th", {}, "Where"), h("th", {}, "Count"))),
    h("tbody", {}, ...items.map((i) => h("tr", {}, h("td", {}, i.what), h("td", {}, place(i)), h("td", {}, i.count ?? "–"))))));
  const runs = h("div", { class: "card" }, h("h3", {}, "Where each agent ran"),
    h("p", { class: "muted" }, "The latest agent runs of this project: the model type, and the process or terminal command that produced the answer. Non-interactive agents run on your machine through the agent bridge, in a temporary empty folder that is removed after the call."),
    h("table", {}, h("thead", {}, h("tr", {}, ...["Agent", "For", "Model", "Where it ran", "Command and folder"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...data.runs.map((r) => h("tr", {},
        h("td", {}, h("button", { class: "link", onclick: () => showAgentRun(r.agent_run_id) }, AGENT_NAMES[r.agent_key] || r.agent_key), h("div", { class: "muted small" }, new Date(r.started_at).toLocaleString())),
        h("td", {}, r.subject), h("td", {}, modelText(r.model), h("div", { class: "muted small" }, r.provider)),
        h("td", {}, r.execution.where, r.execution.host ? h("div", { class: "muted small" }, `${r.execution.host} · ${r.execution.user || ""}`) : null),
        h("td", {}, r.execution.command_line ? h("code", { class: "small" }, r.execution.command_line) : (r.execution.endpoint || "–"),
          r.execution.cwd ? h("div", { class: "muted small" }, r.execution.cwd) : null))))));
  const db = data.database;
  body.replaceChildren(filesCard, table("Inputs: what the agents analyse", data.inputs), table("Outputs: what the analysis produced", data.outputs),
    h("div", { class: "card" }, h("h3", {}, "Database"), h("p", {}, `${db.engine} · container ${db.container} · database ${db.database} · Docker volume ${db.volume}`)), runs);
}

// --- skills ----------------------------------------------------------------------------------------
async function renderSkills(body) {
  const view = state.view;
  const data = await api(`/projects/${state.project.id}/skills`);
  if (view !== state.view) return;
  const msg = h("p", { role: "status" });
  const act = (fn) => async () => { try { await fn(); clearTimers(); renderSkills(body); } catch (err) { flash(msg, err.message, false); } };
  const pending = data.pending_feedback;
  const rows = Object.entries(data.agents).filter(([, skills]) => skills.length).map(([agent, skills]) => h("tr", {},
    h("td", {}, h("strong", {}, AGENT_NAMES[agent] || agent)),
    h("td", {}, ...skills.map((s) => h("div", { class: "row" },
      h("button", { class: `chip ${s.scope}`, onclick: () => showSkill(s.id) }, `${s.name} v${s.version}${s.scope === "project" ? " · project" : ""}`),
      pending[s.id] ? h("span", { class: "muted" }, `${pending[s.id]} feedback`) : null,
      pending[s.id] ? h("button", { class: "ghost", onclick: act(() => api(`/projects/${state.project.id}/skills/${s.id}/improve`, { method: "POST" })) }, "Improve") : null,
      s.scope === "global" ? h("button", { class: "ghost", onclick: act(() => api(`/projects/${state.project.id}/skills/${s.id}/fork`, { method: "POST" })) }, "Customize") : null,
      s.scope === "project" && s.parent_skill_id ? h("button", { class: "ghost", onclick: act(() => api(`/projects/${state.project.id}/skills/${s.id}/promote`, { method: "POST" })) }, "Promote to catalog") : null)))));
  const proposals = data.proposals.map((p) => h("div", { class: "story" },
    h("div", { class: "row" }, h("strong", {}, `${p.skill} → v${p.version}`), h("span", { class: "muted" }, `by ${p.created_by}`)),
    h("p", {}, p.summary), h("ul", {}, ...p.changes.map((c) => h("li", {}, c))),
    h("div", { class: "row" }, h("button", { class: "ghost", onclick: () => showText(`Proposed ${p.skill} v${p.version}`, `/skill-versions/${p.id}`) }, "View"),
      h("button", { onclick: act(() => api(`/skill-versions/${p.id}/decision`, { method: "POST", body: { decision: "approve" } })) }, "Approve"),
      h("button", { class: "danger", onclick: act(() => api(`/skill-versions/${p.id}/decision`, { method: "POST", body: { decision: "reject" } })) }, "Reject"))));
  body.replaceChildren(
    h("p", { class: "muted" }, "This project started with the base project's skills. Agents apply these skills in every analysis. Your comments, repaired outputs and warnings become feedback; once enough feedback builds up for a skill, the Skill Improver proposes a new version for your approval."),
    msg,
    h("div", { class: "card" }, h("div", { class: "row" }, h("h3", { style: "flex:1" }, "Skills applied by each agent"),
      h("button", { class: "secondary", onclick: () => download(`/projects/${state.project.id}/skills/export`, "skills.zip") }, "Export as .claude/skills (ZIP)")),
      h("table", {}, h("tbody", {}, ...rows))),
    h("div", { class: "card" }, h("h3", {}, `Improvement proposals (${proposals.length})`), ...(proposals.length ? proposals : [h("p", { class: "muted" }, "None yet.")])),
    h("div", { class: "card" }, h("h3", {}, "Project's own skills"),
      ...(data.project_skills.length ? data.project_skills.map((s) => h("button", { class: "chip project", onclick: () => showSkill(s.id) }, `${s.name} v${s.version} (${s.source})`))
        : [h("p", { class: "muted" }, "None yet. Customize a catalog skill or improve one from feedback.")])));
}

async function showSkill(id) {
  const s = await api(`/skills/${id}`);
  panel(`${s.name} v${s.version} (${s.scope})`, h("p", {}, s.description),
    h("p", { class: "muted" }, `Versions: ${s.versions.map((v) => `v${v.version} ${v.status}`).join(" · ")}`), h("pre", {}, s.skill_md));
}

// --- agent impact on one requirement ----------------------------------------------------------------
async function renderImpact(r) {
  const data = await api(`/projects/${state.project.id}/requirements/${r.key}/impact?lang=${state.lang}`);
  return h("div", { class: "card" },
    h("div", { class: "row" }, h("h3", { style: "flex:1" }, "What each agent contributed to this task"),
      h("button", { class: "ghost", onclick: () => openGuide("agents") }, "About the agents")),
    h("div", { class: "impact" }, ...data.agents.map((a) => h("div", { class: `impact-row a-${a.agent_key}` },
      h("div", { class: "impact-who" }, h("strong", {}, a.agent),
        a.model ? h("div", { class: "meta" }, modelText(a.model, `${a.simulated ? " (simulated)" : ""}${a.effort ? ` · ${a.effort}` : ""}`))
          : h("div", { class: "meta" }, "not run"),
        a.agent_run_id ? h("button", { class: "ghost small", onclick: () => showAgentRun(a.agent_run_id) }, "Input and output") : null),
      h("div", {},
        h("div", {}, ...a.contributions.filter((c) => c.count).map((c) => h("span", { class: "count" }, h("b", {}, c.count), ` ${c.label}`))),
        h("div", { class: "muted small" }, a.effect),
        a.skills.length ? h("div", {}, h("span", { class: "muted small" }, "Skills: "), ...a.skills.map((k) => h("span", { class: "chip" }, k))) : null,
        a.warnings.length ? h("div", { class: "error small" }, a.warnings.join("; ")) : null)))));
}

// --- guide ------------------------------------------------------------------------------------------
async function openGuide(anchor) {
  clearTimers();
  const g = await api(`/guide?lang=${state.lang}`);
  const view = $("#project-view");
  const stageAgents = (key) => g.agents.filter((a) => a.stage === key);
  const agentCard = (a) => h("div", { class: `agent guide-agent a-${a.key}`, id: `agent-${a.key}` },
    h("h4", {}, `${a.order}. ${a.name}`),
    h("p", {}, a.impact),
    h("p", { class: "meta" }, h("strong", {}, "Receives: "), a.receives),
    h("p", { class: "meta" }, h("strong", {}, "You see: "), a.you_see),
    h("p", { class: "meta" }, h("strong", {}, "Default model: "),
      modelText(a.default_model.model, a.default_model.provider === "simulation" ? " (simulated)" : ` via ${a.default_model.provider}`)),
    a.default_skills.length ? h("div", {}, ...a.default_skills.map((k) => h("span", { class: "chip" }, k))) : null,
    h("details", {}, h("summary", {}, "Its instructions"), h("pre", {}, a.instructions),
      h("p", { class: "meta" }, "Output: ", a.output_fields.join(", "))));
  const stage = (s, i) => h("li", { class: `stage ${s.status}` },
    h("div", { class: "row" }, h("strong", {}, `${i + 1}. ${s.title}`),
      h("span", { class: `status ${s.status === "available" ? "ready" : ""}` }, s.status === "available" ? "available now" : "planned")),
    h("p", {}, s.text),
    stageAgents(s.key).length ? h("div", { class: "pipeline-flow" },
      ...stageAgents(s.key).flatMap((a, j) => [j ? h("span", { class: "arrow", "aria-hidden": "true" }, "→") : null,
        h("a", { href: `#agent-${a.key}`, class: `by a-${a.key}` }, h("span", { class: "dot" }), a.name)])) : null);
  view.replaceChildren(h("article", { class: "guide" },
    h("div", { class: "row" }, h("h1", { style: "flex:1" }, g.title),
      h("button", { class: "secondary", onclick: () => state.project ? openProject(state.project) : view.replaceChildren(h("p", { class: "muted" }, "Choose or create a project.")) }, "Back to projects")),
    h("p", { class: "lead" }, g.summary),
    guideVisual(g),
    h("h2", {}, "Getting started"),
    h("ol", { class: "steps" }, ...g.getting_started.map((s) => h("li", {}, h("strong", {}, s.title), h("p", {}, s.text), h("p", { class: "meta" }, s.where)))),
    h("h2", {}, "The journey of a task"),
    h("p", { class: "muted" }, "Each requirement moves through these stages. Agents work inside a stage; you decide between stages."),
    h("ol", { class: "stages" }, ...g.stages.map(stage)),
    h("h2", { id: "agents" }, "The agent team and its effect on your task"),
    h("p", { class: "muted" }, "Agents work in this order. Each receives the work of the agents before it, applies its skills, and its output is validated before the next agent starts."),
    h("div", { class: "pipeline" }, ...g.agents.map(agentCard)),
    h("h2", {}, "How quality is kept"), h("ul", {}, ...g.quality_gates.map((q) => h("li", {}, q))),
    h("h2", {}, "Deliverables"),
    h("table", {}, h("tbody", {}, ...g.deliverables.map((d) => h("tr", {}, h("td", {}, h("strong", {}, d.title)), h("td", {}, d.description),
      h("td", { class: "muted" }, d.produced_by ? (d.produced_by === "system" ? "generated from the analysis" : `by ${g.agents.find((a) => a.key === d.produced_by)?.name}`) : "not available"))))),
    h("h2", {}, "Skills"), h("p", {}, g.skills),
    h("h2", {}, "Questions"), ...g.faq.map((f) => h("details", {}, h("summary", {}, f.q), h("p", {}, f.a)))));
  if (anchor) document.getElementById(anchor)?.scrollIntoView({ behavior: "smooth" });
  else view.scrollTop = 0;
}

// The visual part of the guide: the life cycle (who acts at each phase), what is new, a sprint card's journey, the
// knowledge loop and the project folder's two layouts.
function guideVisual(g) {
  if (!g.lifecycle) return null;
  const detail = h("div", { class: "lc-detail", role: "region", "aria-live": "polite" });
  const show = (p, el) => {
    flow.querySelectorAll(".lc-phase").forEach((x) => x.setAttribute("aria-pressed", String(x === el)));
    detail.replaceChildren(h("div", { class: `lc-card actor-${p.actor}` },
      h("div", { class: "row" }, h("span", { class: "lc-icon" }, p.icon), h("strong", {}, p.title), h("span", { class: `chip actor-chip actor-${p.actor}` }, g.actors[p.actor])),
      h("p", {}, p.text),
      state.project ? h("button", { class: "ghost small", onclick: () => openProject(state.project, p.tab) }, `${T("Open in")} ${state.project.name} →`) : null));
  };
  const flow = h("div", { class: "lc-flow" }, ...g.lifecycle.flatMap((p, i) => {
    const el = h("button", { type: "button", class: `lc-phase actor-${p.actor}`, "aria-pressed": "false", onclick: () => show(p, el) },
      h("span", { class: "lc-step" }, String(i + 1)), h("span", { class: "lc-icon" }, p.icon), h("span", { class: "lc-title" }, p.title));
    return [i ? h("span", { class: "lc-arrow", "aria-hidden": "true" }, "→") : null, el];
  }));
  const legend = h("div", { class: "row wrap lc-legend" }, ...Object.entries(g.actors).map(([k, v]) => h("span", { class: `chip actor-chip actor-${k}` }, v)));
  const task = h("div", { class: "tf-flow" }, ...g.task_flow.flatMap((s, i) => [i ? h("span", { class: "lc-arrow", "aria-hidden": "true" }, "→") : null,
    h("div", { class: `tf-state status-${s.key}` }, statusBadge(s.key), h("div", { class: "muted small" }, s.who))]));
  const loop = h("div", { class: "kl-flow" }, ...g.knowledge_loop.flatMap((s, i) => [i ? h("span", { class: "lc-arrow", "aria-hidden": "true" }, "→") : null,
    h("div", { class: "kl-step" }, h("span", { class: "lc-step" }, String(i + 1)), h("span", {}, s))]), h("span", { class: "lc-arrow kl-back", "aria-hidden": "true" }, "↺"));
  setTimeout(() => { const first = flow.querySelector(".lc-phase"); if (first) show(g.lifecycle[0], first); }, 0);
  return h("section", { class: "guide-visual" },
    h("h2", {}, `🧭 ${T("The life cycle of a project")}`),
    h("p", { class: "muted" }, T("Click a phase to see what happens in it, who acts, and where to find it.")), legend, flow, detail,
    h("h2", {}, `✨ ${T("What's new")}`),
    h("div", { class: "wn-grid" }, ...g.whats_new.map((w) => h("div", { class: "wn-card" }, h("strong", {}, w.title), h("p", { class: "small" }, w.text)))),
    h("h2", {}, `🃏 ${T("The journey of a sprint card")}`), task,
    h("ul", { class: "tf-loops" }, ...g.task_loops.map((l) => h("li", {}, l))),
    h("h2", {}, `🧠 ${T("The knowledge loop")}`), loop,
    h("h2", {}, `📁 ${T("The project folder")}`),
    h("div", { class: "layout-grid" },
      h("div", {}, h("h3", {}, T("One sub-project (simple)")), h("pre", { class: "layout-tree", dir: "ltr" }, g.layouts.simple)),
      h("div", {}, h("h3", {}, T("Two or more (expanded automatically)")), h("pre", { class: "layout-tree", dir: "ltr" }, g.layouts.expanded))));
}

$("#guide-link").addEventListener("click", () => openGuide());

if (state.token) start().catch(logout); else logout();

// --- sprints and the board --------------------------------------------------------------------------
const TASK_TYPE = { backend: "Backend task", frontend: "Frontend task", testing: "Testing task", ux: "UX task", devops: "DevOps task", data: "Data task" };
const taskType = (t) => TASK_TYPE[t] || t;
const NEXT_LABEL = { ready: "Mark ready", in_progress: "Start", code_review: "Send to code review", ready_for_testing: "Ready for testing",
  testing: "Start testing", done: "Done", bug_reported: "Report a bug", blocked: "Block", unblock: "Unblock",
  human_review: "Ask a human", backlog: "Back to backlog", cancelled: "Cancel task" };
const NOTE_MOVES = ["code_review", "bug_reported", "blocked", "cancelled", "human_review"];

const sprintTitle = (s) => (s.name && s.name !== s.key ? `${s.key} · ${s.name}` : s.key);

// --- backlog: the approved epics -> stories -> tasks -------------------------------------------------------
const TASK_FILTERS = { all: "All", open: "Open (not in a sprint)", sprint: "In a sprint", done: "Done" };

async function renderBacklog(body) {
  const view = state.view;
  const epics = await api(`/projects/${state.project.id}/backlog`);
  if (view !== state.view) return;
  const tasks = epics.flatMap((e) => e.stories.flatMap((s) => s.tasks)).filter((t) => t.status !== "cancelled");
  const filter = h("select", { "aria-label": "Show tasks" }, ...Object.entries(TASK_FILTERS).map(([k, v]) => h("option", { value: k }, v)));
  const search = h("input", { type: "search", dir: "auto", placeholder: "Search epics, stories and tasks", "aria-label": "Search" });
  const list = h("div", {});
  const sort = h("select", { "aria-label": T("Sort") }, ...Object.entries(BACKLOG_SORTS).map(([k, v]) => h("option", { value: k }, T(v))));
  sort.value = localStorage.getItem("backlog-sort") || "key";
  const keep = (t) => t.status !== "cancelled" && ({ all: true, open: t.status === "backlog" && !t.sprint, sprint: !!t.sprint && t.status !== "done",
    done: t.status === "done" })[filter.value];
  const matches = (text) => !search.value.trim() || (text || "").toLowerCase().includes(search.value.trim().toLowerCase());
  const draw = () => list.replaceChildren(...sortItems(epics, sort.value).map((e) => {
    const stories = sortItems(e.stories, sort.value).map((s) => ({ s, ts: sortItems(s.tasks, sort.value).filter((t) => keep(t) && (matches(`${e.key} ${e.title} ${s.key} ${s.title} ${t.key} ${t.title}`))) }))
      .filter((x) => x.ts.length);
    if (!stories.length) return null;
    const pct = e.tasks_total ? Math.round((100 * e.tasks_done) / e.tasks_total) : 0;
    return h("details", { class: "card epic" },
      h("summary", {}, h("div", { class: "row" }, h("span", { class: "chip epic-chip" }, T("Epic")), itemLink(e.key), h("span", { dir: "auto", style: "flex:1" }, itemLink(e.key, e.title)),
        h("span", { class: "chip" }, e.requirement_key || ""), e.requirement_priority ? h("span", { class: `chip prio-${e.requirement_priority}` }, e.requirement_priority) : null,
        e.phase ? h("span", { class: `status ${e.phase.status}` }, e.phase.key) : h("span", { class: "muted small" }, T("not in a phase")),
        h("span", { class: "muted small" }, `${e.points} ${T("points")} · ${e.tasks_done}/${e.tasks_total}`)),
        itemDates(e),
        h("div", { class: "progress" }, h("span", { style: `width:${pct}%` }))),
      e.business_value ? h("p", { class: "muted small", dir: "auto" }, e.business_value) : null,
      ...stories.map(({ s, ts }) => h("details", { class: "story-block" },
        h("summary", {}, h("span", { class: "row" }, h("span", { class: "chip story-chip" }, T("Story")), itemLink(s.key), h("span", { dir: "auto", style: "flex:1" }, itemLink(s.key, s.title)),
          h("span", { class: "chip" }, s.priority), h("span", { class: "muted small" }, `${ts.length} ${T("tasks")}`),
          ts.some((t) => t.attachments.length) ? h("span", { class: "chip attach-chip", title: T("Has attachments") }, "📎") : null), itemDates(s)),
        h("div", { class: "muted small", dir: "auto" }, `${s.as_a} · ${s.i_want} · ${s.so_that}`), byBadge(s.produced_by),
        h("table", { class: "compact" }, h("thead", {}, h("tr", {}, ...["Task", "Title", "Attached", "Type", "Pts", "Status", "Sprint", "Depends on", "Created", "Updated"].map((x) => h("th", {}, T(x))))),
          h("tbody", {}, ...ts.map((t) => h("tr", {}, h("td", {}, itemLink(t.key)),
            h("td", { dir: "auto" }, itemLink(t.key, t.title), " ", ...(t.design_roles || []).map((r) => h("span", { class: "chip design-chip", title: `${T("Suggested")}: ${T(DESIGN_ROLES[r].label)}` }, DESIGN_ROLES[r].icon)),
              h("button", { class: "ghost small", onclick: () => showGraphics(t.key) }, "Design")),
            h("td", {}, taskAttachments(t)),
            h("td", { class: "muted" }, t.type),
            h("td", {}, String(t.estimate_points)), h("td", {}, statusBadge(t.status)), h("td", {}, t.sprint ? h("span", { class: "chip" }, t.sprint) : "–"),
            h("td", { class: "muted" }, t.depends_on.join(", ") || "–"),
            h("td", { class: "muted small nowrap", title: fullDate(t.created_at) }, shortDate(t.created_at)),
            h("td", { class: "muted small nowrap", title: fullDate(t.updated_at) }, shortDate(t.updated_at)))))))));
  }).filter(Boolean));
  filter.addEventListener("change", draw); search.addEventListener("input", draw);
  sort.addEventListener("change", () => { localStorage.setItem("backlog-sort", sort.value); draw(); });
  const pts = (list) => list.reduce((a, t) => a + t.estimate_points, 0);
  const open = tasks.filter((t) => t.status === "backlog" && !t.sprint), done = tasks.filter((t) => t.status === "done");
  body.replaceChildren(h("div", { class: "card" }, h("h2", {}, "Backlog"),
    h("p", { class: "muted" }, "The ready work extracted by the approved requirement analyses: epics, their stories and tasks. The Delivery Planner plans phases and sprints from it in the Plans tab."),
    epics.length ? h("div", { class: "row backlog-stats" },
      ...[[epics.length, "epics"], [epics.reduce((a, e) => a + e.stories.length, 0), "stories"], [tasks.length, "tasks"], [pts(tasks), "points"],
          [open.length, "open"], [done.length, "done"]].map(([n, label]) => h("span", { class: "stat" }, h("b", {}, String(n)), ` ${T(label)}`)),
      h("button", { class: "secondary small", onclick: () => openProject(state.project, "plans") }, "Plan delivery"))
      : h("p", { class: "warn" }, "The backlog is empty: approve a requirement analysis in the Requirements tab."),
    epics.length ? h("div", { class: "row" }, filter, search, h("label", { class: "row small" }, T("Sort"), sort)) : null), list);
  draw();
}

// Sorting and dates of epics, stories and tasks.
const BACKLOG_SORTS = { key: "By key", created_desc: "Newest first", created_asc: "Oldest first", updated_desc: "Recently updated", updated_asc: "Least recently updated" };
function sortItems(items, how) {
  const num = (k) => Number(String(k).split("-")[1]) || 0;
  const at = (x, f) => (x[f] ? new Date(x[f]).getTime() : 0);
  const by = { key: (a, b) => num(a.key) - num(b.key),
    created_desc: (a, b) => at(b, "created_at") - at(a, "created_at") || num(b.key) - num(a.key),
    created_asc: (a, b) => at(a, "created_at") - at(b, "created_at") || num(a.key) - num(b.key),
    updated_desc: (a, b) => at(b, "updated_at") - at(a, "updated_at") || num(b.key) - num(a.key),
    updated_asc: (a, b) => at(a, "updated_at") - at(b, "updated_at") || num(a.key) - num(b.key) }[how] || ((a, b) => num(a.key) - num(b.key));
  return [...items].sort(by);
}
const dateLocale = () => (state.lang === "ar" ? "ar-EG" : "en-GB");
function shortDate(x) { return x ? new Date(x).toLocaleDateString(dateLocale(), { day: "numeric", month: "short", year: "numeric" }) : "–"; }
function fullDate(x) { return x ? new Date(x).toLocaleString(dateLocale(), { dateStyle: "full", timeStyle: "short" }) : ""; }
function itemDates(x) {
  if (!x.created_at) return null;
  const changed = x.updated_at && Math.abs(new Date(x.updated_at) - new Date(x.created_at)) > 60000;
  return h("div", { class: "muted small item-dates" },
    h("span", { title: fullDate(x.created_at) }, `${T("Created")} ${shortDate(x.created_at)}`),
    changed ? h("span", { title: fullDate(x.updated_at) }, ` · ${T("Updated")} ${shortDate(x.updated_at)}`) : null);
}

// --- the details dialog of a backlog item (epic F-n, story S-n, task T-n) ----------------------------------------
// A key or title that opens the dialog; inside a <summary> it does not open or close the section.
function itemLink(key, text) {
  return h("button", { type: "button", class: `link item-link${text ? "" : " item-key"}`, title: T("Show details"),
    onclick: (ev) => { ev.preventDefault(); ev.stopPropagation(); showItem(key); } }, text || key);
}

// What a task this one depends on produced: its chosen designs and its development result.
function dependencyCard(d) {
  const dev = d.development;
  return h("div", { class: "dep-card" },
    h("div", { class: "row" }, itemLink(d.key), h("span", { dir: "auto" }, d.title), statusBadge(d.status)),
    ...(d.designs || []).map((x) => h("div", { class: "small", dir: "auto" }, `${DESIGN_ROLES[x.role]?.icon || "🎨"} ${T(x.role_label)}: “${x.name}” — `, ...x.files.flatMap((f, i) => [i ? ", " : "", h("code", {}, f)]))),
    dev ? h("div", { class: "small", dir: "auto" }, `⚙ ${dev.summary || T("Developed")}`, dev.commit ? h("span", { class: "muted" }, ` · ${dev.commit.slice(0, 7)} · ${dev.tests_passed ? T("tests passed") : T("tests not passed")}`) : null,
      dev.changed_files?.length ? h("div", { class: "muted" }, ...dev.changed_files.slice(0, 12).flatMap((f, i) => [i ? ", " : "", h("code", {}, f)])) : null) : null);
}

// Attachments of other tasks linked to a task as input (a logo or icons made for another task, a UX spec, a mockup):
// the list with Remove, and a picker of the project's other attachments with Add. The task's design roles and its
// developer receive them.
function linkedInputs(taskKey, { compact = false } = {}) {
  const box = h("div", { class: "linked-inputs" }, h("p", { class: "muted small" }, T("Loading…")));
  const base = `/projects/${state.project.id}/tasks/${taskKey}/inputs`;
  const thumb = (a) => a.available !== false ? designThumbnail(a, a.design_asset_id) : h("span", { class: "chip" }, DESIGN_ROLES[a.role]?.icon || "📎");
  const draw = (data) => {
    const msg = h("span", { class: "muted small" });
    const act = async (fn) => { msg.textContent = ""; try { draw(await fn()); } catch (err) { msg.textContent = err.message; msg.className = "error small"; } };
    const rows = data.linked.map((a) => h("div", { class: `row attach-row${a.available ? "" : " unavailable"}` }, thumb(a),
      h("span", { style: "flex:1" }, h("strong", { dir: "auto" }, a.name || "–"),
        h("div", { class: "muted small" }, a.available ? [`${T(DESIGN_ROLES[a.role]?.label || "Design")} · `, itemLink(a.task), ` · ${T({ selected: "chosen", not_selected: "not chosen" }[a.status] || "not chosen yet")} · `, ...a.files.flatMap((f, i) => [i ? ", " : "", h("code", {}, f)])]
          : `${a.task || ""} · ${T("No longer available: the design was removed")}`),
        a.note ? h("div", { class: "small", dir: "auto" }, `${T("How to use it")}: ${a.note}`) : null),
      h("button", { class: "ghost small", "data-perm": "agents.run", onclick: () => act(() => api(`${base}/${a.design_asset_id}`, { method: "DELETE" })) }, "Remove")));
    const pick = h("select", {}, h("option", { value: "" }, T("Choose an attachment of another task…")),
      ...data.available.map((a) => h("option", { value: a.design_asset_id }, `${a.task} · ${DESIGN_ROLES[a.role]?.icon || ""} ${T(DESIGN_ROLES[a.role]?.label || "Design")} · “${a.name}”${a.status === "selected" ? ` (${T("chosen")})` : a.status === "not_selected" ? ` (${T("not chosen")})` : ""}`)));
    const note = h("input", { type: "text", placeholder: T("How this task should use it (optional), e.g. the logo in the header"), dir: "auto" });
    const preview = h("div", { class: "row" });
    pick.addEventListener("change", () => { const a = data.available.find((x) => x.design_asset_id === pick.value); preview.replaceChildren(...(a ? [thumb(a), h("span", { class: "muted small", dir: "auto" }, a.concept || "")] : [])); });
    const add = h("button", { class: "small", "data-perm": "agents.run", onclick: () => { if (!pick.value) { msg.textContent = T("Choose an attachment first."); return; }
      act(() => api(base, { method: "POST", body: { design_asset_id: pick.value, note: note.value.trim() } })); } }, "Link as input");
    box.replaceChildren(
      rows.length ? h("div", { class: "stack" }, ...rows) : h("p", { class: "muted small" }, T("No attachments of other tasks are linked.")),
      data.available.length ? h("div", { class: "link-picker" }, h("div", { class: "row wrap" }, pick, note, add), preview)
        : h("p", { class: "muted small" }, T("The other tasks have no attachments to link yet.")), msg);
    applyPermissions(box);
  };
  api(base).then(draw).catch((err) => box.replaceChildren(h("p", { class: "error small" }, err.message)));
  return compact ? h("details", { class: "deps-box" }, h("summary", { class: "small" }, T("Attachments linked from other tasks")), box) : box;
}

const ITEM_TABS = [["details", "Details"], ["attachments", "Attachments"], ["history", "History"], ["outputs", "Agent outputs"], ["logs", "Logs"]];

async function showItem(key, tab = "details") {
  let dlg = document.getElementById("item-dialog");
  if (!dlg) {
    dlg = h("dialog", { id: "item-dialog", class: "item-dialog", "aria-labelledby": "item-dialog-title" });
    dlg.addEventListener("click", (ev) => { if (ev.target === dlg) dlg.close(); });  // a click on the backdrop closes it
    dlg.addEventListener("close", () => setParams({ item: null, item_tab: null }));
    document.body.append(dlg);
  }
  setParams({ item: key, item_tab: tab === "details" ? null : tab, design: null, role: null });
  dlg.replaceChildren(h("p", { class: "muted" }, T("Loading…")));
  if (!dlg.open) dlg.showModal();
  let d;
  try { d = await api(`/projects/${state.project.id}/backlog-items/${key}`); }
  catch (err) { dlg.replaceChildren(h("p", { class: "error" }, err.message), h("button", { onclick: () => dlg.close() }, "Close")); return; }
  const text = (v) => v === null || v === undefined || v === "" ? h("span", { class: "muted" }, "–") : h("span", { dir: "auto", class: "pre-line" }, String(v));
  const list = (items) => items && items.length ? h("ul", {}, ...items.map((i) => h("li", { dir: "auto" }, typeof i === "string" ? i : JSON.stringify(i)))) : h("span", { class: "muted" }, "–");
  const field = (label, value) => h("div", { class: "kv-row" }, h("div", { class: "muted small" }, T(label)), value);
  const json = (v) => h("pre", { class: "json-out", dir: "auto" }, typeof v === "string" ? v : JSON.stringify(v, null, 2));
  const det = d.details;
  const body = [];
  if (d.type === "task") {
    body.push(field("Description", text(det.description)), field("Acceptance criteria", list(det.acceptance_criteria)),
      h("div", { class: "grid-2col" }, field("Type", text(det.type)), field("Status", statusBadge(det.status)), field("Points", text(det.points)),
        field("Sprint", text(det.sprint)), field("Assignee", text(det.assignee)), field("Status reason", text(det.status_reason)),
        field("Depends on", det.depends_on.length ? h("span", {}, ...det.depends_on.flatMap((k, i) => [i ? ", " : "", itemLink(k)])) : text(null)),
        field("Needed by", det.blocks.length ? h("span", {}, ...det.blocks.flatMap((k, i) => [i ? ", " : "", itemLink(k)])) : text(null))));
  } else if (d.type === "story") {
    body.push(h("p", { dir: "auto" }, `${T("As")} ${det.as_a}, ${T("I want")} ${det.i_want}, ${T("so that")} ${det.so_that}.`),
      h("div", { class: "grid-2col" }, field("Priority", text(det.priority)), field("Status", statusBadge(det.status))),
      field("Acceptance criteria", det.acceptance_criteria.length ? h("ul", {}, ...det.acceptance_criteria.map((c) => h("li", { dir: "auto" }, h("span", { class: "chip" }, c.kind), " ", c.text, h("span", { class: "muted small" }, ` · ${AGENT_NAMES[c.by] || c.by}`)))) : text(null)),
      det.ux_spec ? h("details", {}, h("summary", {}, T("UX spec")), json(det.ux_spec)) : null,
      det.test_scenarios.length ? h("details", {}, h("summary", {}, `${T("Test scenarios")} (${det.test_scenarios.length})`), json(det.test_scenarios)) : null);
  } else {
    body.push(field("Description", text(det.description)), field("Business value", text(det.business_value)),
      h("div", { class: "grid-2col" }, field("Priority", text(det.priority)), field("Status", statusBadge(det.status))));
  }
  if (d.type === "task") {
    const out = d.outputs || {};
    body.push(h("div", { class: "item-outputs" }, h("strong", {}, T("Recorded outputs")), h("span", { class: "muted small" }, ` ${T("(given to the tasks that depend on this one)")}`),
      (out.designs?.length || out.development) ? dependencyCard({ key: d.key, title: d.title, status: det.status, ...out }) : h("p", { class: "muted small" }, T("Nothing recorded yet: choose a design or finish its development."))),
      h("div", { class: "item-outputs" }, h("strong", {}, T("Inputs from the tasks it depends on")),
        d.inputs_from_dependencies.length ? h("div", { class: "stack" }, ...d.inputs_from_dependencies.map(dependencyCard))
          : h("p", { class: "muted small" }, T(det.depends_on.length ? "Its dependencies have not produced anything yet." : "It depends on no other task."))),
      h("div", { class: "item-outputs" }, h("strong", {}, T("Attachments linked from other tasks")), h("span", { class: "muted small" }, ` ${T("(logos, icons, UX specs or mockups made for another task, used by this one)")}`),
        linkedInputs(d.key)));
  }
  const rq = d.requirement;
  body.push(h("div", { class: "item-req" }, h("div", { class: "row" }, h("strong", {}, `${rq.key} · `), h("span", { dir: "auto" }, rq.title), h("span", { class: `chip prio-${rq.priority}` }, rq.priority), statusBadge(rq.analysis_status)),
    h("div", { class: "small muted pre-line", dir: "auto" }, rq.description)));
  const parentLinks = Object.entries(d.parent || {}).map(([kind, p]) => h("span", { class: "row" }, h("span", { class: "muted small" }, T(kind === "epic" ? "Epic" : "Story")), itemLink(p.key), h("span", { dir: "auto" }, p.title)));
  if (parentLinks.length) body.unshift(h("div", { class: "row wrap" }, ...parentLinks));
  if (d.children.length) body.push(field(d.type === "epic" ? "Stories" : "Tasks", h("ul", { class: "item-children" }, ...d.children.map((c) => h("li", {},
    itemLink(c.key), " ", h("span", { dir: "auto" }, c.title), " ", statusBadge(c.status), c.points ? h("span", { class: "muted small" }, ` · ${c.points} ${T("points")}`) : null,
    c.tasks ? h("ul", {}, ...c.tasks.map((t) => h("li", {}, itemLink(t.key), " ", h("span", { dir: "auto" }, t.title), " ", statusBadge(t.status)))) : null)))));

  const attach = d.attachments.length ? h("div", { class: "stack" }, ...d.attachments.map((a) => a.kind === "design"
    ? h("div", { class: "row attach-row" }, designThumbnail(a),
        h("span", {}, h("strong", { dir: "auto" }, a.name), h("div", { class: "muted small" }, `${T(DESIGN_ROLES[a.role]?.label || "Design")} · ${a.task || ""} · ${a.formats.join(", ")}`)), statusBadge(a.status),
        h("span", { class: "row" },
          h("button", { class: "ghost small", onclick: () => { dlg.close(); showGraphics(a.task, a.role); } }, "Open design"),
          h("button", { class: "ghost small", "data-perm": "agents.run", onclick: () => { dlg.close(); showGraphics(a.task, a.role, { improve: a.id }); } }, a.status === "selected" ? "Improve the chosen design" : "Improve this design"),
          h("button", { class: "ghost small", "data-perm": "agents.run", onclick: () => { dlg.close(); showGraphics(a.task, a.role, { regenerate: true }); } }, "Regenerate")))
    : h("div", { class: "row attach-row" }, h("span", { class: "chip" }, "📄"), h("span", {}, h("strong", { dir: "auto" }, a.title), h("div", { class: "muted small" }, `${a.type} · ${(a.files || []).join(", ")}`)), statusBadge(a.status))))
    : h("p", { class: "muted" }, "Nothing is attached yet.");

  const history = d.history.length ? h("ol", { class: "timeline" }, ...d.history.map((e) => h("li", {},
    h("div", { class: "row" }, h("span", { class: `chip hist-${e.kind}` }, T(e.kind.replace(/_/g, " "))), h("span", { dir: "auto" }, e.text),
      e.by ? h("span", { class: "muted small" }, `· ${AGENT_NAMES[e.by] || e.by}`) : null, h("span", { style: "flex:1" }),
      e.at ? h("time", { class: "muted small" }, new Date(e.at).toLocaleString()) : null),
    e.note ? (typeof e.note === "string" ? h("div", { class: "small pre-line", dir: "auto" }, e.note) : h("details", {}, h("summary", { class: "small" }, T("Details")), json(e.note))) : null)))
    : h("p", { class: "muted" }, "No history yet.");

  const outputs = d.agent_outputs.length ? h("div", { class: "stack" }, ...d.agent_outputs.map((o) => h("div", { class: `card agent-out a-${o.agent_key}` },
    h("div", { class: "row" }, h("strong", {}, T(o.agent)), o.part === "stories" ? h("span", { class: "muted small" }, T("its stories")) : null, modelText(o.model),
      h("span", { style: "flex:1" }), o.agent_run_id ? h("button", { class: "ghost small", onclick: () => { dlg.close(); showAgentRun(o.agent_run_id); } }, "Full input and output") : null),
    json(o.output)))) : h("p", { class: "muted" }, "No agent output found for this item.");

  const logs = d.runs.length ? h("div", { class: "stack" }, ...d.runs.map((r) => h("div", { class: "card" },
    h("div", { class: "row" }, h("strong", {}, r.label), statusBadge(r.status), h("span", { class: "muted small" }, new Date(r.created_at).toLocaleString())),
    r.agents.length ? h("table", { class: "compact" }, h("tbody", {}, ...r.agents.map((a) => h("tr", {},
      h("td", {}, h("button", { class: "link", onclick: () => { dlg.close(); showAgentRun(a.agent_run_id); } }, T(a.agent))), h("td", {}, modelText(a.model)), h("td", {}, statusBadge(a.status)),
      h("td", { class: "muted small" }, `⏱ ${duration(a.seconds) || "–"} · ${num(a.input_tokens)} ${T("in")} / ${num(a.output_tokens)} ${T("out")}`))))) : null,
    consoleView(r.workflow_run_id, false)))) : h("p", { class: "muted" }, "No runs yet.");

  const panes = { details: h("div", { class: "stack" }, ...body.filter(Boolean)), attachments: attach, history, outputs, logs };
  const counts = { attachments: d.attachments.length, history: d.history.length, outputs: d.agent_outputs.length, logs: d.runs.length };
  const tabs = ITEM_TABS.map(([k, label]) => h("button", { type: "button", role: "tab", class: "q-tab", "aria-selected": String(k === tab),
    onclick: () => { setParams({ item_tab: k === "details" ? null : k }); tabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.k === k))); Object.entries(panes).forEach(([pk, p]) => { p.hidden = pk !== k; }); } },
    T(label), counts[k] !== undefined ? h("span", { class: "chip" }, String(counts[k])) : null));
  tabs.forEach((t, i) => { t.dataset.k = ITEM_TABS[i][0]; });
  Object.entries(panes).forEach(([k, p]) => { p.hidden = k !== tab; p.classList.add("item-pane"); });
  dlg.replaceChildren(
    h("div", { class: "item-head row" }, h("span", { class: `chip ${d.type}-chip` }, T({ epic: "Epic", story: "Story", task: "Task" }[d.type])),
      h("strong", { id: "item-dialog-title" }, d.key), h("span", { dir: "auto", class: "item-title" }, d.title), byBadge(d.produced_by), h("span", { style: "flex:1" }),
      h("button", { class: "ghost", onclick: () => dlg.close(), "aria-label": T("Close") }, "✕")),
    h("div", { class: "tabs q-tabs", role: "tablist" }, ...tabs), ...Object.values(panes));
}

// What is attached to a task: the chosen graphics (thumbnails), variants waiting for a choice, the latest agent work.
function taskAttachments(t) {
  const items = [];
  for (const a of t.attachments || []) {
    const title = `${T(DESIGN_ROLES[a.role]?.label || "Design")}: ${a.name} (${a.formats.join(", ")})`;
    if (a.preview) {  // a picture: click to enlarge it
      const img = designImage({ id: a.id, name: a.name }, a.preview);
      img.className = "attach-thumb";
      const views = designViews(a);
      items.push(h("button", { class: "attach", title: `${title} · ${T("Click to enlarge")}`, onclick: () => openDesignViewer(a, views, Math.max(0, views.findIndex((v) => v.format === a.preview))) }, img));
    } else items.push(h("button", { class: "chip", title, onclick: () => showGraphics(t.key, a.role) }, `${DESIGN_ROLES[a.role]?.icon || "📎"} ✓`));
  }
  if (t.design_variants) items.push(h("button", { class: "chip design-chip", title: T("Design variants waiting for your choice"), onclick: () => showGraphics(t.key) }, `🎨 ${t.design_variants}`));
  if (t.execution) items.push(h("button", { class: `chip exec-${t.execution.status}`, title: T("Agent work on this task"), onclick: () => showExecution(t.execution.id) },
    `⚙ ${T(t.execution.status)}${t.execution.commit ? ` · ${t.execution.commit.slice(0, 7)}` : ""}`));
  return items.length ? h("span", { class: "row attachments" }, ...items) : h("span", { class: "muted" }, "–");
}

// --- graphic design: the optional Graphic Designer on a task ---------------------------------------------------
const DESIGN_KINDS = { logo: "Logo", icon: "Icon", icon_set: "Icon set", illustration: "Illustration", animation: "Animation" };

function designImage(asset, format) {
  const img = h("img", { alt: asset.name, class: "design-img" });
  api(`/design-assets/${asset.id}/file?format=${format}`, { raw: true }).then(async (res) => { img.src = URL.createObjectURL(await res.blob()); }).catch(() => {});
  return img;
}

// A variant's preview: images for graphics; the flow diagram and the spec for UX; the mockup at desktop and mobile
// width for UI (in a sandboxed frame: no scripts, no access to this page).
// What a design shows as pictures: UI mockups as desktop and mobile screenshots, the UX flow diagram, the graphics.
function designViews(a) {
  if (a.role === "ui_designer") return [["desktop.png", "Desktop", 1280], ["mobile.png", "Mobile", 390]].map(([format, label, width]) => ({ format, label, width, live: true }));
  if (a.role === "task_ux_designer") return [{ format: "svg", label: "User flow" }];
  return [{ format: a.formats.includes("png") ? "png" : "svg", label: "Image" }, ...(a.formats.includes("gif") ? [{ format: "gif", label: "Animation" }] : [])];
}

// A picture of a design that enlarges on click. A UI mockup without a screenshot (no Chromium on the server) falls
// back to the live, sandboxed page, scaled down.
function designShot(a, view, all, index) {
  const img = h("img", { alt: `${a.name} · ${T(view.label)}`, class: `design-img${view.live ? " ui-shot" : ""}` });
  const box = h("button", { type: "button", class: `shot-thumb${view.live ? ` ${view.format.split(".")[0]}` : ""}`, title: T("Click to enlarge"),
    onclick: () => openDesignViewer(a, all, index) }, img, view.live ? h("span", { class: "muted small" }, T(view.label)) : null);
  api(`/design-assets/${a.id}/file?format=${view.format}`, { raw: true }).then(async (res) => { img.src = URL.createObjectURL(await res.blob()); })
    .catch(() => { if (view.live) box.replaceWith(liveFrame(a, view)); });
  return box;
}

function liveFrame(a, view, scaled = true) {
  const width = view.width === 1280 ? 1024 : 390;
  const f = h("iframe", { sandbox: "", title: `${a.name} · ${T(view.label)}`, class: scaled ? `ui-frame w${width}` : "ui-live" });
  if (!scaled) f.style.width = `${view.width}px`;
  api(`/design-assets/${a.id}/file?format=html`, { raw: true }).then(async (res) => { f.srcdoc = await res.text(); }).catch(() => {});
  return scaled ? h("div", { class: "ui-frame-box" }, h("div", { class: "muted small" }, T(view.label)), h("div", { class: `ui-frame-clip w${width}` }, f)) : f;
}

// The enlarged view: one picture at a time (tabs or ← → between them), fit to the window or actual size (click the
// picture), download, and for UI mockups the live page.
function openDesignViewer(a, views, index = 0) {
  let dlg = document.getElementById("design-viewer");
  if (!dlg) {
    dlg = h("dialog", { id: "design-viewer", class: "design-viewer", "aria-label": T("Design preview") });
    dlg.addEventListener("click", (ev) => { if (ev.target === dlg) dlg.close(); });
    document.body.append(dlg);
  }
  let current = index, actual = false, live = false;
  const stage = h("div", { class: "viewer-stage" });
  const tabs = h("div", { class: "tabs", role: "tablist" });
  const draw = () => {
    const view = views[current];
    tabs.replaceChildren(...views.map((v, i) => h("button", { type: "button", role: "tab", class: `tab${i === current ? " active" : ""}`, "aria-selected": String(i === current),
      onclick: () => { current = i; live = false; draw(); } }, T(v.label))));
    if (live) { stage.replaceChildren(liveFrame(a, view, false)); stage.className = "viewer-stage live"; return; }
    const img = h("img", { alt: `${a.name} · ${T(view.label)}`, class: actual ? "actual" : "fit", title: T(actual ? "Click to fit the window" : "Click for actual size"),
      onclick: () => { actual = !actual; draw(); } });
    api(`/design-assets/${a.id}/file?format=${view.format}`, { raw: true }).then(async (res) => { img.src = URL.createObjectURL(await res.blob()); })
      .catch((err) => stage.replaceChildren(h("p", { class: "muted" }, err.message), view.live ? liveFrame(a, view, false) : ""));
    stage.className = `viewer-stage${actual ? " actual" : ""}`;
    stage.replaceChildren(img);
  };
  const key = (ev) => {
    if (!dlg.open) return document.removeEventListener("keydown", key);
    const step = { ArrowRight: 1, ArrowLeft: -1 }[ev.key];
    if (step && views.length > 1) { current = (current + step + views.length) % views.length; live = false; draw(); }
  };
  document.addEventListener("keydown", key);
  dlg.replaceChildren(
    h("div", { class: "row viewer-head" }, h("strong", { dir: "auto" }, a.name), h("span", { class: "muted small" }, T(DESIGN_ROLES[a.role]?.label || "Design")), views.length > 1 ? tabs : null, h("span", { style: "flex:1" }),
      h("button", { type: "button", class: "ghost small", onclick: () => { actual = !actual; live = false; draw(); } }, "Fit / actual size"),
      views.some((v) => v.live) ? h("button", { type: "button", class: "ghost small", onclick: () => { live = !live; draw(); } }, "Live page") : null,
      h("button", { type: "button", class: "ghost small", onclick: () => downloadDesign(a, views[current].format) }, "↓ Download"),
      h("button", { type: "button", class: "ghost small", "aria-label": T("Close"), onclick: () => dlg.close() }, "✕")),
    stage);
  draw();
  if (!dlg.open) dlg.showModal();
}

function designPreview(a) {
  const views = designViews(a);
  const shots = h("div", { class: `design-previews${a.role === "ui_designer" ? " ui-previews" : ""}` }, ...views.map((v, i) => designShot(a, v, views, i)));
  if (a.role === "task_ux_designer") {
    const spec = h("pre", { class: "ux-spec", dir: "auto" }, "…");
    const box = h("details", {}, h("summary", {}, T("Read the UX spec")), spec);
    box.addEventListener("toggle", async () => { if (box.open && spec.textContent === "…") spec.textContent = await api(`/design-assets/${a.id}/file?format=md`); }, { once: false });
    return h("div", {}, shots, box);
  }
  return shots;
}

// A small picture of any design (attachments, linked inputs) that enlarges on click.
function designThumbnail(a, id = a.id) {
  const asset = { ...a, id };
  const views = designViews(asset);
  if (a.role !== "graphic_designer" && a.role !== "ui_designer" && a.role !== "task_ux_designer") return h("span", { class: "chip" }, "📎");
  if (a.role === "graphic_designer" && !a.formats?.some((f) => f === "png" || f === "svg")) return h("span", { class: "chip" }, DESIGN_ROLES[a.role]?.icon || "📎");
  const shot = designShot(asset, { ...views[0], live: false }, views, 0);
  shot.classList.add("mini");
  return shot;
}

async function downloadDesign(asset, format) {
  const res = await api(`/design-assets/${asset.id}/file?format=${format}&download=true`, { raw: true });
  const a = h("a", { href: URL.createObjectURL(await res.blob()), download: `${asset.name}.${format}` });
  document.body.append(a); a.click(); a.remove();
}

// "Preview inputs": what a design role will receive (its fixed instructions, and the context, which the owner can
// edit), then "Run with these inputs". getPreview() -> the preview; run(contextOverride) starts the run.
function inputsEditor(getPreview, run, label = "Preview inputs") {
  const box = h("div", { class: "inputs-box", hidden: true });
  const msg = h("span", { class: "small", role: "status" });
  const open = h("button", { type: "button", class: "ghost small", onclick: async () => {
    open.disabled = true;
    try {
      const p = await getPreview();
      const area = h("textarea", { rows: "14", dir: "auto", class: "inputs-text", "aria-label": T("What the agent will receive") });
      area.value = p.user_message;
      const count = h("span", { class: "muted small" });
      const recount = () => { count.textContent = `${area.value.length.toLocaleString()} / ${p.max_characters.toLocaleString()} ${T("characters")}`; };
      area.addEventListener("input", recount); recount();
      box.replaceChildren(
        h("div", { class: "row" }, h("strong", {}, `${T("What the")} ${T(p.agent)} ${T("will receive")}`), modelText(p.model.model), h("span", { style: "flex:1" }),
          h("button", { type: "button", class: "ghost small", onclick: () => { box.hidden = true; } }, "✕")),
        h("p", { class: "muted small" }, T("This is the context the agent works from: the project, the task, its story and criteria, your notes, and the design being improved. Add or change anything, then run with it.")),
        h("details", {}, h("summary", { class: "small" }, T("Its instructions (fixed)")), h("pre", { class: "json-out", dir: "auto" }, p.system_prompt)),
        area, count,
        h("div", { class: "row" }, h("button", { type: "button", class: "small", onclick: async () => {
          try { await run(area.value); box.hidden = true; } catch (err) { flash(msg, err.message, false); } } }, "Run with these inputs"),
          h("button", { type: "button", class: "ghost small", onclick: () => { area.value = p.user_message; recount(); } }, "Reset"), msg));
      box.hidden = false;
      area.focus({ preventScroll: true });
    } catch (err) { flash(msg, err.message, false); box.hidden = false; box.replaceChildren(msg); }
    open.disabled = false;
  } }, label);
  return { button: open, box };
}

const DESIGN_ROLES = { graphic_designer: { icon: "🎨", label: "Graphic Designer" }, task_ux_designer: { icon: "🧭", label: "UX Designer (task)" },
  ui_designer: { icon: "🖥", label: "UI Designer" } };

// The design panel of a task: one tab per design role (on or off, suggested or not and why), the request form, and the
// variants. "Ask the suggested roles" lets the platform choose the roles from the task's type and text.
async function showGraphics(taskKey, role, focus = {}) {
  const pid = state.project.id;
  const data = await api(`/projects/${pid}/tasks/${taskKey}/graphics`);
  const again = (r) => showGraphics(taskKey, r || current);
  const roles = data.roles;
  let current = role || Object.keys(roles).find((r) => roles[r].suggested && roles[r].enabled) || Object.keys(roles).find((r) => roles[r].suggested) || "graphic_designer";
  const runsBox = h("div", {});
  const createButtons = {};
  const msg = h("p", { role: "status" });
  const suggestedOn = Object.entries(roles).filter(([, r]) => r.suggested && r.enabled);
  const top = h("div", { class: "row wrap" },
    h("span", { class: "muted" }, T("Suggested for this task") + ": "),
    ...(Object.entries(roles).filter(([, r]) => r.suggested).map(([k, r]) => h("span", { class: "chip", title: r.reason }, `${DESIGN_ROLES[k].icon} ${T(r.label)}`))),
    Object.values(roles).some((r) => r.suggested) ? null : h("span", { class: "muted" }, T("none")),
    suggestedOn.length ? h("button", { class: "secondary small", "data-perm": "agents.run", onclick: async () => {
      try { const r = await api(`/projects/${pid}/tasks/${taskKey}/design/suggested`, { method: "POST" });
        flash(msg, `${T("Asked")}: ${r.started.map((x) => T(DESIGN_ROLES[x.role].label)).join(", ") || "–"}${r.skipped.length ? ` · ${T("not asked")}: ${r.skipped.map((x) => `${T(DESIGN_ROLES[x.role].label)} (${x.reason})`).join(", ")}` : ""}`); again(); }
      catch (err) { flash(msg, err.message, false); } } }, "Ask the suggested roles") : null);
  const forms = {};
  const tabs = Object.entries(roles).map(([k, r]) => h("button", { type: "button", role: "tab", class: "q-tab", "aria-selected": String(k === current),
    onclick: () => { current = k; setParams({ role: k }); tabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.role === k))); Object.entries(forms).forEach(([fk, f]) => { f.hidden = fk !== k; }); } },
    `${DESIGN_ROLES[k].icon} ${T(r.label)}`, r.suggested ? h("span", { class: "chip", title: r.reason }, T("suggested")) : null, r.enabled ? null : h("span", { class: "muted small" }, ` (${T("off")})`)));
  tabs.forEach((t, i) => { t.dataset.role = Object.keys(roles)[i]; });
  for (const [k, r] of Object.entries(roles)) {
    const busy = data.runs.some((x) => x.request.role === k && ["queued", "running"].includes(x.status));
    const why = h("div", {}, r.suggested ? h("p", { class: "small" }, `${T(r.by === "scrum_master" ? "Suggested by the Scrum Master" : r.by === "task_type" ? "Suggested from the task type" : "Suggested from the task text")}: ${T(r.reason)}`) : null,
      r.inputs.length ? h("p", { class: "small builds-on" }, `${T("Builds on")}: `, ...r.inputs.flatMap((i, n) => [n ? " · " : "",
        `${DESIGN_ROLES[i.role].icon} ${T(DESIGN_ROLES[i.role].label)} “${i.name}” `, h("span", { class: i.chosen ? "ok" : "warn" }, i.chosen ? `✓ ${T("chosen")}` : T("latest, not chosen yet"))])) : null);
    if (!r.enabled) {
      forms[k] = h("div", { class: "card stack" }, why, h("p", { class: "warn" }, `${T(r.label)}: ${T("off for this project")}`),
        h("button", { class: "secondary", "data-perm": "project.edit", onclick: async () => {
          try { state.project = await api(`/projects/${pid}`, { method: "PATCH", body: { analysis_options: { ...(state.project.analysis_options || {}), [k]: true } } }); again(k); }
          catch (err) { flash(msg, err.message, false); } } }, `${T("Turn on")} ${T(r.label)}`));
    } else {
      const variants = h("select", { "aria-label": "Variants" }, ...[1, 2, 3, 4].map((n) => h("option", { value: n, selected: n === (k === "task_ux_designer" ? 1 : k === "ui_designer" ? 2 : 3) }, String(n))));
      const notes = h("textarea", { rows: "2", dir: "auto", placeholder: k === "graphic_designer" ? "Style, colours, mood, what to avoid (optional)" : k === "ui_designer" ? "Look and feel, brand, density, what to avoid (optional)" : "What matters in this flow (optional)", "aria-label": "Notes" });
      const chooser = modelChooser([k]);
      const extra = [];
      const body = () => ({ role: k, variants: Number(variants.value), notes: notes.value, models: chooser.read() });
      let read = body;
      if (k === "graphic_designer") {
        const kind = h("select", { "aria-label": "Kind" }, ...Object.entries(DESIGN_KINDS).map(([v, l]) => h("option", { value: v }, T(l))));
        if (/icon|أيقون/i.test(data.task.title)) kind.value = "icon";
        const fmt = Object.fromEntries(["svg", "png", "gif"].map((f) => { const c = h("input", { type: "checkbox", style: "width:auto" }); c.checked = f !== "gif"; if (f === "svg") c.disabled = true; return [f, c]; }));
        kind.addEventListener("change", () => { if (kind.value === "animation") fmt.gif.checked = true; });
        extra.push(h("label", {}, "Kind", kind), h("span", { class: "row" }, ...["svg", "png", "gif"].map((f) => h("label", { class: "row" }, fmt[f], f === "gif" ? T("animated GIF") : f.toUpperCase()))));
        read = () => ({ ...body(), kind: kind.value, formats: Object.entries(fmt).filter(([, c]) => c.checked).map(([f]) => f) });
      } else if (k === "ui_designer") {
        const devices = h("select", { "aria-label": "Devices" }, ...[["both", "Mobile and desktop"], ["mobile", "Mobile"], ["desktop", "Desktop"]].map(([v, l]) => h("option", { value: v }, T(l))));
        extra.push(h("label", {}, "Devices", devices));
        read = () => ({ ...body(), devices: devices.value });
      }
      createButtons[k] = h("button", { disabled: busy, onclick: async () => {
        try { await api(`/projects/${pid}/tasks/${taskKey}/graphics`, { method: "POST", body: read() }); again(k); }
        catch (err) { flash(msg, err.message, false); } } }, busy ? "Working…" : "Create designs");
      forms[k] = h("div", { class: "card stack", "data-perm": "agents.run" }, why,
        h("p", { class: "muted small" }, T({ graphic_designer: "Logos, icons, illustrations and animations: SVG, with PNG and animated GIF.",
          task_ux_designer: "How the task works: the flow step by step, every state, interactions, messages and accessibility.",
          ui_designer: "How the screens look and respond: HTML/CSS mockups, responsive, with their states." }[k])),
        h("div", { class: "row wrap" }, ...extra, h("label", {}, "Variants", variants)), notes, chooser.element,
        (() => { const ed = inputsEditor(() => api(`/projects/${pid}/tasks/${taskKey}/graphics/preview`, { method: "POST", body: read() }),
          async (text) => { await api(`/projects/${pid}/tasks/${taskKey}/graphics`, { method: "POST", body: { ...read(), context_override: text } }); again(k); });
          return h("div", { class: "stack" }, h("div", { class: "row" }, createButtons[k], ed.button), ed.box); })());
    }
    forms[k].hidden = k !== current;
  }
  const drawRuns = (d) => {
    runsBox.replaceChildren(...d.runs.map((run) => designRunCard(run, again, taskKey)));
    for (const [k, b] of Object.entries(createButtons)) {  // the forms stay (no redraw); only their buttons follow the work
      const busy = d.runs.some((x) => x.request.role === k && ["queued", "running"].includes(x.status));
      b.disabled = busy; b.textContent = T(busy ? "Working…" : "Create designs");
    }
  };
  drawRuns(data);
  const chosen = data.selected.length ? h("div", { class: "ok" }, T("Chosen for this task; developers get them in the repository at"), " ",
    ...data.selected.flatMap((sel, i) => [i ? " · " : "", `${DESIGN_ROLES[sel.role]?.icon || ""} `, ...sel.repo_paths.flatMap((p, j) => [j ? ", " : "", h("code", {}, p)])])) : null;
  const quiet = async () => {
    if (!runsBox.isConnected) return;
    let d;
    try { d = await api(`/projects/${pid}/tasks/${taskKey}/graphics`); } catch { setTimeout(quiet, 4000); return; }
    if (!runsBox.isConnected) return;
    // the owner is writing in a form or the inputs editor here: wait, so nothing they typed is lost
    const busyHere = runsBox.contains(document.activeElement) || runsBox.querySelector(".inputs-box:not([hidden]), details.improve[open], details.regen[open]");
    if (busyHere) { setTimeout(quiet, 2500); return; }
    drawRuns(d);
    if (d.runs.some((r) => ["queued", "running"].includes(r.status))) setTimeout(quiet, 2500);
  };
  if (data.runs.some((r) => ["queued", "running"].includes(r.status))) setTimeout(quiet, 2500);
  const deps = data.from_dependencies.length ? h("details", { class: "deps-box" }, h("summary", { class: "small" }, `${T("Inputs from the tasks it depends on")} (${data.from_dependencies.length})`),
    ...data.from_dependencies.map((d) => dependencyCard(d))) : null;
  const designBox = panel(`${T("Design")} · ${data.task.key} · ${data.task.title}`, top, deps, linkedInputs(data.task.key, { compact: true }), chosen, h("div", { class: "tabs q-tabs", role: "tablist" }, ...tabs), ...Object.values(forms), msg, runsBox);
  designBox.dataset.design = data.task.key;
  setParams({ design: data.task.key, role: current, item: null, item_tab: null });
  // opened from the task dialog: go straight to improving a variant, or to regenerating the role's latest run
  const target = focus.improve ? runsBox.querySelector(`details.improve[data-asset="${focus.improve}"]`)
    : focus.regenerate ? [...runsBox.querySelectorAll("details.regen")].find((d) => d.closest(".card")?.dataset.role === current) : null;
  if (target) { target.open = true; target.scrollIntoView({ block: "center" }); target.querySelector("textarea")?.focus({ preventScroll: true }); }
}

function designRunCard(run, again, taskKey) {
    const live = ["queued", "running"].includes(run.status);
    const rq = run.request;
    const regen = () => {
      const changes = h("textarea", { rows: "2", dir: "auto", placeholder: "What to change for the new variants (colours, shapes, mood, …)", "aria-label": "Changes" });
      const count = h("select", { "aria-label": "Variants" }, ...[1, 2, 3, 4].map((n) => h("option", { value: n, selected: n === rq.variants }, String(n))));
      const m = h("span", { class: "small", role: "status" });
      const graphic = rq.role === "graphic_designer" || !rq.role;
      const regenBody = () => ({ role: rq.role || "graphic_designer", kind: graphic ? rq.kind : "logo", formats: graphic ? rq.formats : ["svg"],
        devices: rq.devices || "both", variants: Number(count.value), notes: [rq.notes, changes.value.trim()].filter(Boolean).join("\n") });
      const url = `/projects/${state.project.id}/tasks/${taskKey}/graphics`;
      const ed = inputsEditor(() => api(`${url}/preview`, { method: "POST", body: regenBody() }),
        async (text) => { await api(url, { method: "POST", body: { ...regenBody(), context_override: text } }); again(rq.role); });
      return h("details", { class: "regen", "data-perm": "agents.run" }, h("summary", {}, "Regenerate with changes"), changes,
        h("div", { class: "row" }, h("label", {}, "Variants", count), h("button", { class: "small", onclick: async () => {
          try { await api(url, { method: "POST", body: regenBody() }); again(rq.role); }
          catch (err) { flash(m, err.message, false); } } }, "Regenerate"), ed.button, m), ed.box);
    };
    const improve = (a) => {
      const fb = h("textarea", { rows: "2", dir: "auto", placeholder: "What to improve in this design", "aria-label": "Improvements" });
      const count = h("select", { "aria-label": "Versions" }, ...[1, 2, 3].map((n) => h("option", { value: n, selected: n === 2 }, String(n))));
      const m = h("span", { class: "small", role: "status" });
      const improveBody = () => { if (fb.value.trim().length < 2) throw new Error(T("Say what to improve")); return { feedback: fb.value.trim(), variants: Number(count.value) }; };
      const ed = inputsEditor(() => api(`/design-assets/${a.id}/improve/preview`, { method: "POST", body: improveBody() }),
        async (text) => { await api(`/design-assets/${a.id}/improve`, { method: "POST", body: { ...improveBody(), context_override: text } }); again(); });
      return h("details", { class: "improve", "data-perm": "agents.run", "data-asset": a.id }, h("summary", {}, a.status === "selected" ? "Improve the chosen design" : "Improve this design"), fb,
        h("div", { class: "row" }, h("label", {}, "Versions", count), h("button", { class: "small", onclick: async () => {
          try { await api(`/design-assets/${a.id}/improve`, { method: "POST", body: improveBody() }); again(); }
          catch (err) { flash(m, err.message, false); } } }, "Improve"), ed.button, m), ed.box);
    };
    const role = rq.role || "graphic_designer";
    const cm = h("span", { class: "small", role: "status" });
    // Stop while the agent works; Clear its results afterwards (useless or empty), asking first for a chosen design
    const stopOrClear = live
      ? h("button", { class: "danger small", "data-perm": "agents.run", onclick: async () => {
          try { await api(`/workflow-runs/${run.id}/stop`, { method: "POST" }); flash(cm, T("Stopping…")); }
          catch (err) { flash(cm, err.message, false); } } }, "Stop")
      : h("button", { class: "ghost small", "data-perm": "agents.run", title: T("Delete these results (the run stays in the history)"), onclick: async () => {
          if (!confirm(T("Clear these results? Their variants and files are deleted."))) return;
          try { await api(`/design-runs/${run.id}`, { method: "DELETE" }); again(role); }
          catch (err) {
            if (/chosen/.test(err.message) && confirm(T("This run includes the design chosen for the task. Clear it too?"))) {
              await api(`/design-runs/${run.id}?force=true`, { method: "DELETE" }); again(role);
            } else flash(cm, err.message, false);
          } } }, "🗑 Clear results");
    // a failed or stopped run: ask again exactly the same (request, models, edited inputs)
    const retryButton = ["failed", "cancelled", "stopped"].includes(run.status)
      ? h("button", { class: "small", "data-perm": "agents.run", title: T("Run it again with the same request, models and inputs"), onclick: async (ev) => {
          ev.currentTarget.disabled = true;
          try { await api(`/design-runs/${run.id}/retry`, { method: "POST" }); again(role); }
          catch (err) { ev.currentTarget.disabled = false; flash(cm, err.message, false); } } }, `↻ ${T("Retry")}`) : null;
    return h("div", { class: "card", "data-role": role },
      h("div", { class: "muted small" }, `${DESIGN_ROLES[role].icon} ${T(DESIGN_ROLES[role].label)}`),
      rq.retry_of ? h("p", { class: "muted small" }, T("Retry of a run that did not finish")) : null,
      rq.base_name ? h("p", { class: "muted small", dir: "auto" }, `${T("Improvement of")} “${rq.base_name}”: ${rq.feedback}`) : null,
      rq.waiting_for ? h("p", { class: "warn small" }, `⏳ ${T("Waiting for the")} ${T(DESIGN_ROLES[rq.waiting_for.role]?.label || rq.waiting_for.role)} ${T("to finish; it then starts from its result")}`) : null,
      h("div", { class: "row" }, h("strong", {}, T(DESIGN_KINDS[run.request.kind] || { flow: "Flow and states", screens: "Screens" }[run.request.kind] || run.request.kind)), h("span", { class: "muted small" },
        ` · ${run.request.variants} ${T("variants")} · ${run.request.formats.join(", ")} · ${new Date(run.created_at).toLocaleString()}`), statusBadge(run.status),
        run.steps[0]?.model ? modelText(run.steps[0].model) : null, h("span", { style: "flex:1" }), retryButton, stopOrClear, cm),
      run.error ? h("p", { class: "error" }, run.error) : null,
      consoleView(run.id, live),
      run.assets.length ? h("div", { class: "design-grid" }, ...run.assets.map((a) => h("div", { class: `design-card ${a.status}` },
        designPreview(a),
        h("div", { class: "row" }, h("strong", { dir: "auto" }, `${a.variant}. ${a.name}`), statusBadge(a.status)),
        h("div", { class: "small muted", dir: "auto" }, a.concept),
        a.palette.length ? h("div", { class: "row" }, ...a.palette.map((c) => h("span", { class: "swatch", title: c, style: `background:${c}` }))) : null,
        h("div", { class: "row wrap" },
          a.status === "selected" ? h("button", { class: "ghost small", "data-perm": "approvals.decide", onclick: async () => { await api(`/design-assets/${a.id}/unselect`, { method: "POST" }); again(); } }, "Unselect")
            : h("button", { class: "small", "data-perm": "approvals.decide", onclick: async () => { await api(`/design-assets/${a.id}/select`, { method: "POST" }); again(); } }, "Use this design"),
          ...a.formats.map((f) => h("button", { class: "ghost small", onclick: () => downloadDesign(a, f) }, `↓ ${f.toUpperCase()}`)),
          h("button", { class: "ghost small", "data-perm": "agents.run", title: T("Remove this variant"), onclick: async () => {
            const chosen = a.status === "selected";
            if (!confirm(T(chosen ? "This is the design chosen for the task. Remove it?" : "Remove this variant and its files?"))) return;
            try { await api(`/design-assets/${a.id}${chosen ? "?force=true" : ""}`, { method: "DELETE" }); again(role); }
            catch (err) { alert(err.message); } } }, "🗑")),
        improve(a)))) : null,
      !live && !rq.base_name ? regen() : null);
}

// --- delivery plans: requirements -> phases -> sprints ------------------------------------------------------
const PLAN_AGENTS = ["requirements_learner", "delivery_planner"];
const READINESS_CLASS = { ready: "ok", needs_answers: "warn", risky: "bad" };

function requirementCard(c) {
  return h("div", { class: "req-card" },
    h("div", { class: "row" }, h("strong", {}, c.key), h("span", { class: `chip prio-${c.priority}` }, c.priority), statusBadge(c.analysis_status),
      c.phase ? h("span", { class: "chip" }, c.phase) : null),
    h("div", { dir: "auto" }, c.title),
    h("div", { class: "muted small" }, c.tasks ? `${c.points} ${T("points")} · ${c.tasks_done}/${c.tasks} ${T("tasks done")}` : T("No tasks yet")));
}

function epicCard(e) {
  return h("div", { class: "req-card" },
    h("div", { class: "row" }, h("strong", {}, e.key), h("span", { class: "chip" }, e.requirement), h("span", { class: `chip prio-${e.priority}` }, e.priority)),
    h("div", { dir: "auto" }, e.title),
    h("div", { class: "muted small" }, `${e.points} ${T("points")} · ${e.tasks_done}/${e.tasks} ${T("tasks done")}`));
}

function suggestionCard(phase, sg, canCreate) {
  const open = sg.tasks.filter((t) => t.status === "backlog" && !t.sprint);
  const msg = h("span", { class: "small", role: "status" });
  return h("div", { class: `suggestion${sg.next ? " next" : ""}` },
    h("div", { class: "row" }, h("strong", { dir: "auto" }, sg.name), h("span", { class: "chip" }, `${sg.points} ${T("points")}`),
      sg.next ? h("span", { class: "status active" }, T("next")) : null,
      h("span", { style: "flex:1" }),
      canCreate && open.length ? h("button", { class: "small", "data-perm": "sprints.manage", onclick: async () => {
        try { const sp = await api(`/projects/${state.project.id}/delivery-phases/${phase.key}/suggestions/${sg.index}/sprint`, { method: "POST" });
          flash(msg, `${sp.key} ${T("proposed: approve it in the Sprints tab")}`); }
        catch (err) { flash(msg, err.message, false); } } }, "Create this sprint") : null, msg),
    sg.goal ? h("div", { class: "small", dir: "auto" }, sg.goal) : null,
    h("table", { class: "compact" }, h("tbody", {}, ...sg.tasks.map((t) => h("tr", {},
      h("td", {}, h("strong", {}, t.key)), h("td", { dir: "auto" }, t.title || ""), h("td", { class: "muted" }, t.type || ""),
      h("td", {}, t.points !== undefined ? String(t.points) : ""), h("td", {}, t.sprint ? h("span", { class: "chip" }, t.sprint) : statusBadge(t.status || "")))))),
    sg.rationale ? h("div", { class: "muted small", dir: "auto" }, sg.rationale) : null);
}

function phaseCard(p, actions) {
  const pct = p.tasks ? Math.round((100 * p.tasks_done) / p.tasks) : 0;
  return h("div", { class: `phase-card phase-${p.status}` },
    h("div", { class: "row" }, h("strong", {}, p.key), h("span", { dir: "auto", style: "flex:1" }, p.name), statusBadge(p.status)),
    p.goal ? h("p", { dir: "auto" }, p.goal) : null,
    h("div", { class: "progress", title: `${pct}%` }, h("span", { style: `width:${pct}%` })),
    h("div", { class: "muted small" }, `${p.points} ${T("points")} · ${p.tasks_done}/${p.tasks} ${T("tasks done")}`),
    p.epics && p.epics.length ? h("div", { class: "phase-reqs" }, ...p.epics.map(epicCard)) : h("div", { class: "phase-reqs" }, ...p.requirements.map(requirementCard)),
    p.sprint_suggestions && p.sprint_suggestions.length ? h("details", { class: "suggestions", open: p.status !== "done" },
      h("summary", {}, h("strong", {}, `${T("Suggested sprints")} (${p.sprint_suggestions.length})`)),
      ...p.sprint_suggestions.map((sg) => suggestionCard(p, sg, actions && p.status === "active"))) : null,
    p.rationale ? h("details", {}, h("summary", {}, "Why this phase"), h("p", { dir: "auto" }, p.rationale)) : null,
    p.exit_criteria.length ? h("details", {}, h("summary", {}, "Exit criteria"), h("ul", {}, ...p.exit_criteria.map((x) => h("li", { dir: "auto" }, x)))) : null,
    actions ? actions(p) : null);
}

function insightsTable(insights) {
  const rows = (insights && insights.insights) || [];
  if (!rows.length) return null;
  return h("details", { class: "card" }, h("summary", {}, h("strong", {}, "What the Requirements Learner understood")),
    h("table", {}, h("thead", {}, h("tr", {}, ...["Requirement", "Summary", "Size", "Readiness", "Depends on", "Risks", "From the history"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...rows.map((i) => h("tr", {}, h("td", {}, h("strong", {}, i.requirement_key)), h("td", { dir: "auto" }, i.summary),
        h("td", {}, String(i.size_points)), h("td", {}, h("span", { class: READINESS_CLASS[i.readiness] }, T(i.readiness.replace(/_/g, " ")))),
        h("td", {}, i.depends_on.join(", ") || "–"), h("td", { dir: "auto" }, i.risks.join("; ") || "–"),
        h("td", { dir: "auto" }, i.notes_from_history.join("; ") || "–"))))),
    insights.lessons_from_delivery?.length ? h("div", {}, h("h3", {}, "Lessons from earlier delivery"), h("ul", {}, ...insights.lessons_from_delivery.map((x) => h("li", { dir: "auto" }, x)))) : null,
    insights.cross_cutting?.length ? h("div", {}, h("h3", {}, "Shared concerns"), h("ul", {}, ...insights.cross_cutting.map((x) => h("li", { dir: "auto" }, x)))) : null);
}

function planView(plan, title, actions) {
  return h("div", { class: "card" }, h("div", { class: "row" }, h("h2", { style: "flex:1" }, title), h("span", { class: "muted" }, `v${plan.version}`), statusBadge(plan.status)),
    plan.summary ? h("p", { dir: "auto" }, plan.summary) : null,
    h("div", { class: "phases" }, ...plan.phases.map((p) => phaseCard(p, actions))),
    plan.sprint_capacity ? h("p", { class: "muted small" }, `${T("Sprint capacity")}: ${plan.sprint_capacity} ${T("points")}`) : null,
    plan.deferred.length ? h("div", {}, h("h3", {}, "Deferred"), h("ul", {}, ...plan.deferred.map((d) => h("li", { dir: "auto" }, h("strong", {}, d.epic_key || d.requirement_key), d.epic_key ? ` (${d.requirement_key})` : "", ` — ${d.reason}`)))) : null,
    plan.risks.length ? h("details", {}, h("summary", {}, "Delivery risks"), h("ul", {}, ...plan.risks.map((r) => h("li", { dir: "auto" }, r)))) : null);
}

// --- custom sprints and phases: the owner picks the epics, stories and tasks -------------------------------------
// A tree of the backlog with tri-state boxes: an epic selects its stories' open tasks, a story its open tasks.
// Tasks that are started, planned or done are shown but cannot be chosen. onChange(selectedTaskKeys) after each click.
function backlogPicker(features, onChange, selectable = null, takenLabel = null) {
  const boxes = [];  // {task, input}
  const open = selectable || ((t) => t.status === "backlog" && !t.sprint);
  const sync = () => {
    for (const group of root.querySelectorAll("[data-group]")) {
      const inner = [...group.closest("details").querySelectorAll("input[data-task]:not(:disabled)")];
      const on = inner.filter((i) => i.checked).length;
      group.checked = inner.length > 0 && on === inner.length;
      group.indeterminate = on > 0 && on < inner.length;
      group.disabled = inner.length === 0;
    }
    onChange(boxes.filter((b) => b.input.checked).map((b) => b.task));
  };
  const groupBox = (label) => {
    const box = h("input", { type: "checkbox", "data-group": "1", "aria-label": label, style: "width:auto" });
    box.addEventListener("click", (ev) => ev.stopPropagation());
    box.addEventListener("change", () => { box.closest("details").querySelectorAll("input[data-task]:not(:disabled)").forEach((i) => { i.checked = box.checked; }); sync(); });
    return box;
  };
  const taskRow = (t) => {
    const input = h("input", { type: "checkbox", "data-task": t.key, disabled: !open(t), style: "width:auto", "aria-label": `${t.key} ${t.title}` });
    input.addEventListener("change", sync);
    boxes.push({ task: t, input });
    return h("label", { class: `pick-task${open(t) ? "" : " taken"}` }, input, h("code", {}, t.key), h("span", { dir: "auto", style: "flex:1" }, t.title),
      h("span", { class: "muted small" }, `${t.type} · ${t.estimate_points} ${T("pts")}`), open(t) ? null : h("span", { class: "chip" }, takenLabel ? takenLabel(t) : t.sprint || T(t.status.replace(/_/g, " "))));
  };
  const root = h("div", { class: "backlog-picker" }, ...features.map((f) => {
    const tasks = f.stories.flatMap((s) => s.tasks);
    const free = tasks.filter(open);
    return h("details", { class: "pick-epic" }, h("summary", {}, h("span", { class: "row" }, groupBox(f.key), h("span", { class: "chip epic-chip" }, T("Epic")), h("code", {}, f.key),
        h("span", { dir: "auto", style: "flex:1" }, f.title), h("span", { class: "muted small" }, `${free.length}/${tasks.length} ${T("open")} · ${free.reduce((a, t) => a + t.estimate_points, 0)} ${T("pts")}`))),
      ...f.stories.map((s) => h("details", { class: "pick-story", open: true }, h("summary", {}, h("span", { class: "row" }, groupBox(s.key), h("span", { class: "chip story-chip" }, T("Story")), h("code", {}, s.key),
          h("span", { dir: "auto" }, s.title))), ...s.tasks.map(taskRow))));
  }));
  setTimeout(sync, 0);
  return root;
}

function customSprintCard(pid, capacityHint, again) {
  const body = h("div", { class: "stack" }, h("p", { class: "muted" }, T("Loading…")));
  const card = h("details", { class: "card custom-sprint", "data-perm": "sprints.manage" }, h("summary", {}, h("strong", {}, T("Create a custom sprint")),
    h("span", { class: "muted small" }, ` — ${T("choose the epics, stories and tasks yourself")}`)), body);
  card.addEventListener("toggle", async () => {
    if (!card.open || card.dataset.loaded) return;
    card.dataset.loaded = "1";
    const features = await api(`/projects/${pid}/backlog`);
    let chosen = [];
    const name = h("input", { placeholder: T("Sprint name (optional)"), maxlength: "200", dir: "auto" });
    const goal = h("textarea", { rows: "2", placeholder: T("Sprint goal: what users can do at the end"), dir: "auto" });
    const days = h("input", { type: "number", min: "1", max: "60", value: "14", style: "width:6rem" });
    const total = h("div", { class: "row wrap pick-total" });
    const msg = h("div", { role: "status" });
    const picker = backlogPicker(features, (tasks) => {
      chosen = tasks;
      const pts = tasks.reduce((a, t) => a + t.estimate_points, 0);
      const keys = new Set(tasks.map((t) => t.key));
      const all = Object.fromEntries(features.flatMap((f) => f.stories.flatMap((s) => s.tasks)).map((t) => [t.key, t]));
      const waiting = tasks.flatMap((t) => (t.depends_on || []).filter((d) => !keys.has(d) && all[d]?.status !== "done").map((d) => `${t.key} → ${d}`));
      total.replaceChildren(...[h("span", { class: "chip" }, `${tasks.length} ${T("tasks")}`), h("span", { class: `chip${capacityHint && pts > capacityHint ? " warn-chip" : ""}` }, `${pts} ${T("points")}${capacityHint ? ` / ${T("capacity")} ${capacityHint}` : ""}`),
        waiting.length ? h("span", { class: "chip warn-chip", title: waiting.join(", ") }, `⚠ ${waiting.length} ${T("depend on unfinished tasks outside the sprint")}`) : null].filter(Boolean));
    });
    const create = h("button", { onclick: async () => {
      if (!chosen.length) return flash(msg, T("Choose at least one task"), false);
      create.disabled = true;
      try {
        const r = await api(`/projects/${pid}/sprints/custom`, { method: "POST", body: { name: name.value.trim(), goal: goal.value.trim(),
          task_keys: chosen.map((t) => t.key), length_days: Number(days.value) || 14 } });
        const notes = [r.not_ready.length ? `${T("Not ready, left in the backlog")}: ${r.not_ready.map((n) => `${n.task} (${n.problems.join("; ")})`).join(", ")}` : "",
          r.waiting_on.length ? `${T("Depend on unfinished tasks")}: ${r.waiting_on.map((w) => `${w.task} → ${w.depends_on}`).join(", ")}` : ""].filter(Boolean);
        again(h("div", { class: "banner" }, `${T("Created")} ${r.key} “${r.name}”: ${r.planned.length} ${T("tasks")}, ${r.points} ${T("points")}. ${T("Start it from the board when you are ready.")}`, ...notes.map((n) => h("div", { class: "small" }, n))));
      } catch (err) { create.disabled = false; flash(msg, err.message, false); }
    } }, "Create the sprint");
    body.replaceChildren(
      h("p", { class: "muted small" }, T("Tick an epic or a story to take all its tasks waiting in the backlog, or tick tasks one by one. The sprint is approved at once and its tasks move to Ready.")),
      picker, total, h("label", {}, T("Name"), name), h("label", {}, T("Goal"), goal), h("label", { class: "row" }, T("Length (days)"), days), msg, create);
  });
  return card;
}

function customPhaseCard(pid, current, again) {
  const body = h("div", { class: "stack" }, h("p", { class: "muted" }, T("Loading…")));
  const card = h("details", { class: "card custom-phase", "data-perm": "sprints.manage" }, h("summary", {}, h("strong", {}, T("Add a custom phase")),
    h("span", { class: "muted small" }, ` — ${T("choose the epics of a delivery phase yourself")}`)), body);
  card.addEventListener("toggle", async () => {
    if (!card.open || card.dataset.loaded) return;
    card.dataset.loaded = "1";
    const features = await api(`/projects/${pid}/backlog`);
    const inPhase = Object.fromEntries((current?.phases || []).filter((p) => p.status !== "done").flatMap((p) => p.epics.map((e) => [e.key, p.key])));
    const done = new Set((current?.phases || []).filter((p) => p.status === "done").flatMap((p) => p.epics.map((e) => e.key)));
    const boxes = features.map((f) => {
      const open = f.stories.flatMap((s) => s.tasks).filter((t) => t.status === "backlog" && !t.sprint);
      const input = h("input", { type: "checkbox", value: f.key, style: "width:auto", disabled: done.has(f.key) });
      return { f, input, row: h("label", { class: "pick-task" }, input, h("code", {}, f.key), h("span", { dir: "auto", style: "flex:1" }, f.title),
        h("span", { class: "muted small" }, `${open.length} ${T("open tasks")} · ${open.reduce((a, t) => a + t.estimate_points, 0)} ${T("pts")}`),
        inPhase[f.key] ? h("span", { class: "chip", title: T("Choosing it moves it out of that phase") }, inPhase[f.key]) : done.has(f.key) ? h("span", { class: "chip" }, T("done")) : null) };
    });
    const name = h("input", { placeholder: T("Phase name"), maxlength: "200", dir: "auto" });
    const goal = h("textarea", { rows: "2", placeholder: T("Goal: what users can do when the phase is delivered"), dir: "auto" });
    const exits = h("textarea", { rows: "3", placeholder: T("Exit criteria, one per line"), dir: "auto" });
    const where = h("select", {}, h("option", { value: "last" }, T("After the other phases")), h("option", { value: "next" }, T("Next (before the other open phases)")));
    const msg = h("div", { role: "status" });
    const create = h("button", { onclick: async () => {
      const keys = boxes.filter((b) => b.input.checked).map((b) => b.f.key);
      if (!keys.length) return flash(msg, T("Choose at least one epic"), false);
      if (!name.value.trim()) return flash(msg, T("Give the phase a name"), false);
      create.disabled = true;
      try {
        const r = await api(`/projects/${pid}/delivery-phases/custom`, { method: "POST", body: { name: name.value.trim(), goal: goal.value.trim(),
          epic_keys: keys, exit_criteria: exits.value.split("\n").map((x) => x.trim()).filter(Boolean), position: where.value } });
        flash(msg, `${T("Added")} ${r.key} · ${r.sprint_suggestions.length} ${T("suggested sprints")}`, true);
        setTimeout(again, 600);
      } catch (err) { create.disabled = false; flash(msg, err.message, false); }
    } }, "Add the phase");
    body.replaceChildren(h("p", { class: "muted small" }, T(current ? "The phase is added to the approved delivery plan; its sprints are suggested from the epics' open tasks." : "There is no approved delivery plan yet: a plan is made with this phase.")),
      h("div", { class: "backlog-picker" }, ...boxes.map((b) => b.row)), h("label", {}, T("Name"), name), h("label", {}, T("Goal"), goal),
      h("label", {}, T("Exit criteria"), exits), h("label", {}, T("Place"), where), msg, create);
  });
  return card;
}

// --- Code & run: how to run the project, where its code is (work mode, sub-projects, Git repositories) ------------
async function renderCode(body) {
  const view = state.view;
  const pid = state.project.id;
  const data = await api(`/projects/${pid}/code`);
  if (view !== state.view) return;
  const again = () => renderCode(body);
  const several = data.parts.length > 1;
  // how to run, per part
  let current = data.parts[0].name;
  const forms = {};
  const runMsg = h("p", { role: "status" });
  for (const p of data.parts) {
    const fields = {};
    const rows = data.fields.map((f) => {
      fields[f.key] = h("textarea", { rows: f.key === "notes" || f.key === "deploy" ? "3" : "2", dir: "auto", class: "mono-area", "aria-label": `${T(f.label)} · ${p.name}` });
      fields[f.key].value = p.run[f.key] || "";
      return h("label", {}, T(f.label), fields[f.key]);
    });
    const draft = h("button", { class: "ghost small", "data-perm": "project.edit", onclick: async () => {
      try {
        const d = await api(`/projects/${pid}/code/suggest?part=${encodeURIComponent(p.name)}`);
        let filled = 0;
        for (const f of data.fields) if (!fields[f.key].value.trim() && d[f.key]) { fields[f.key].value = d[f.key]; filled += 1; }
        flash(runMsg, d.found.length ? `${T("Read from")} ${d.found.join(", ")} · ${filled} ${T("empty fields filled; check them and save")}` : T("Nothing to read yet: the code has no package.json, requirements, pubspec.yaml, Dockerfile…"), d.found.length > 0);
      } catch (err) { flash(runMsg, err.message, false); }
    } }, T("Draft from the code"));
    const save = h("button", { "data-perm": "project.edit", onclick: async () => {
      try { await api(`/projects/${pid}/code`, { method: "PUT", body: { run: { [p.name]: Object.fromEntries(Object.entries(fields).map(([k, el]) => [k, el.value])) } } });
        flash(runMsg, T("Saved. It goes into every new version (HOW-TO-RUN.md) and to the agents."), true); }
      catch (err) { flash(runMsg, err.message, false); }
    } }, "Save");
    const copy = h("button", { class: "ghost small", onclick: async () => {
      const text = [`# ${T("How to run")} ${state.project.name}${several ? ` · ${p.name}` : ""}`, ...data.fields.filter((f) => fields[f.key].value.trim()).map((f) => `\n## ${T(f.label)}\n\n${fields[f.key].value.trim()}`)].join("\n");
      try { await navigator.clipboard.writeText(text); flash(runMsg, T("Copied as Markdown"), true); } catch { flash(runMsg, text, true); }
    } }, T("Copy as Markdown"));
    forms[p.name] = h("div", { class: "stack run-form" }, ...rows, h("div", { class: "row" }, save, draft, copy));
  }
  const runTabs = several ? data.parts.map((p) => h("button", { type: "button", role: "tab", class: "q-tab", "aria-selected": String(p.name === current), "data-part": p.name,
    onclick: () => { current = p.name; runTabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.part === current))); Object.entries(forms).forEach(([k, f]) => { f.hidden = k !== current; }); } }, `📁 ${p.name}`)) : [];
  Object.entries(forms).forEach(([k, f]) => { f.hidden = k !== current; });
  const runCard = h("div", { class: "card" }, h("h2", {}, "How to run"),
    h("p", { class: "muted" }, T("How to install, run, test, build and deploy the project. Every new version carries it as HOW-TO-RUN.md, so the version can be shared or deployed on its own; the developer agents and the Tester read it too.")),
    several ? h("div", { class: "tabs q-tabs", role: "tablist" }, ...runTabs) : null, ...Object.values(forms), runMsg);
  // where the code is
  const msg = h("p", { role: "status" });
  const mode = h("div", { class: "stack" }, ...[["isolated", "In Docker (isolated copy)", "The agents work on a copy in the Docker workspace volume, which the sandbox mounts. Before work starts the copy takes the project folder's develop (with your own commits); every commit, merge and version is pushed back to the project folder with Git at once. For code that needs the sandbox's tools, e.g. mobile apps."],
    ["direct", "Directly in the project folder", "The agents work in the project folder's repository itself: their worktrees are in .worktrees/ next to source (ignored by Git) and the task branches are feature/T-n. Nothing is copied. Tests still run in the sandbox, mounted on the task's worktree. For code you also open and run on this computer, e.g. websites."]]
    .map(([k, label, help]) => h("label", { class: "row choice" }, h("input", { type: "radio", name: "code-mode", value: k, ...(data.mode === k ? { checked: true } : {}) }),
      h("span", {}, h("strong", {}, T(label)), h("br"), h("span", { class: "muted small" }, T(help))))));
  const partRows = h("div", { class: "stack" });
  const addRow = (p = { name: "", folder: "", description: "" }) => {
    const name = h("input", { value: p.name, placeholder: "name, e.g. backend", "aria-label": "Part name", style: "width:10rem" });
    const folder = h("input", { value: p.folder, placeholder: "folder, e.g. backend", "aria-label": "Folder in source", style: "width:10rem" });
    const description = h("input", { value: p.description, placeholder: "What it is (optional)", "aria-label": "Description", dir: "auto", style: "flex:1" });
    const row = h("div", { class: "row part-row" }, name, folder, description, h("button", { class: "ghost small", title: "Remove", onclick: () => row.remove() }, "✕"));
    row.read = () => ({ name: name.value.trim(), folder: folder.value.trim(), description: description.value.trim() });
    partRows.append(row);
  };
  data.parts.forEach((p) => addRow(p));
  const saveCode = h("button", { "data-perm": "project.edit", onclick: async () => {
    const chosen = $("input[name=code-mode]:checked", body)?.value;
    const parts = [...partRows.children].map((r) => r.read()).filter((p) => p.name);
    if (chosen !== data.mode && !confirm(T("Change where the agents work? The project folder keeps all the code and history; the agents' working copies are made again."))) return;
    if (data.layout === "simple" && parts.length > 1 && !confirm(`${T("Add a second sub-project? The project folder expands: the code of")} ${parts[0].name} ${T("moves from source/ to")} ${parts[0].folder || parts[0].name}/source/ ${T("with all its history, and each sub-project gets its own folder with its own CLAUDE.md, docs/ and .agent/.")}`)) return;
    saveCode.disabled = true;
    try { await api(`/projects/${pid}/code`, { method: "PUT", body: { mode: chosen, parts } }); again(); }
    catch (err) { saveCode.disabled = false; flash(msg, err.message, false); }
  } }, "Save");
  const repoView = (p) => {
    const r = p.repository;
    return h("div", { class: "card repo-card" }, h("div", { class: "row" }, h("h3", { style: "flex:1" }, `📁 ${several ? p.name : T("Workspace")}`), p.description ? h("span", { class: "muted small", dir: "auto" }, p.description) : null),
      h("table", { class: "compact" }, h("tbody", {},
        h("tr", {}, h("th", {}, T("Repository")), h("td", {}, h("code", {}, p.host_path || p.path))),
        data.mode === "isolated" ? h("tr", {}, h("th", {}, T("Agents' copy (Docker volume)")), h("td", {}, h("code", {}, p.work_path))) : h("tr", {}, h("th", {}, T("Agents' worktrees")), h("td", {}, h("code", {}, p.work_path))),
        r.exists ? [h("tr", {}, h("th", {}, T("Checked out")), h("td", {}, h("code", {}, r.checked_out || "–"), r.last_commit ? h("span", { class: "muted small" }, ` · ${r.last_commit}`) : null)),
          h("tr", {}, h("th", {}, T("Branches")), h("td", {}, h("div", { class: "row wrap" }, ...r.branches.map((b) => h("span", { class: `chip branch-chip${b === "develop" || b === "main" ? " main-branch" : ""}` }, b))))),
          h("tr", {}, h("th", {}, T("Tags (versions)")), h("td", {}, r.tags.length ? h("div", { class: "row wrap" }, ...r.tags.map((t) => h("span", { class: "chip" }, `🏷 ${t}`))) : h("span", { class: "muted" }, T("none yet")))),
        ] : h("tr", {}, h("td", { colspan: "2", class: "muted" }, T("No code yet: the repository is made when an agent first works on a task."))))),
      r.exists && p.host_path ? h("p", { class: "muted small" }, T("On this computer, once:"), " ", h("code", {}, `git config --global --add safe.directory ${p.host_path}`), " ", T("(the files belong to the container's user); then git log, git diff and your IDE work as in any project.")) : null);
  };
  const where = h("div", { class: "card" }, h("h2", {}, "Where the code is"),
    h("p", { class: "muted" }, T("The project folder's repository is the project's source of truth: develop is the latest development (checked out), main the released code, feature/T-n each task's branch, sprint/SP-n each sprint's, and a tag vN for each version. The agents start from develop, so what you commit there is part of the next task; a finished sprint is merged into develop.")),
    h("h3", {}, T("Where the agents work")), mode,
    h("h3", {}, T("Sub-projects")),
    h("p", { class: "muted small" }, T("A project starts with one sub-project: its code in source/. Add another (a second app, a service, a portal: any kind) and the folder expands: each sub-project gets its own folder with its code in <folder>/source/ (its own Git repository) and its own CLAUDE.md, docs/ and .agent/; the whole project's context stays at the top. Each task works in one sub-project (chosen on its card).")),
    partRows, h("div", { class: "row" }, h("button", { class: "ghost small", "data-perm": "project.edit", onclick: () => addRow() }, `+ ${T("Add a sub-project")}`), saveCode), msg,
    proposalsBlock(data, pid, again));
  const knowledgeSlot = h("div", {});
  body.replaceChildren(technologyCard(data, pid, several, again), knowledgeSlot, runCard, where, ...data.parts.map(repoView));
  knowledgeCard(pid, knowledgeSlot);
}

// The project's shared knowledge: what every agent follows, added by the agents when tasks are done, and by you.
const KNOWLEDGE_SOURCES = { owner: "you", seed: "read from the code" };
const AGENT_LABELS = { backend_developer: "Backend Developer", frontend_developer: "Frontend Developer", code_reviewer: "Code Reviewer",
  security_reviewer: "Security Reviewer", ux_reviewer: "UX Reviewer", tester: "Tester" };
async function knowledgeCard(pid, slot) {
  let data;
  try { data = await api(`/projects/${pid}/knowledge`); } catch { return; }
  const again = () => knowledgeCard(pid, slot);
  const msg = h("p", { role: "status" });
  const fail = (err) => { let t = err.message; try { t = JSON.parse(t).detail || t; } catch {} flash(msg, t, false); };
  const total = data.levels.reduce((a, l) => a + l.sections.reduce((b, s) => b + s.items.length, 0), 0);
  const levelPick = (value) => { const sel = h("select", { "aria-label": T("Level") }, h("option", { value: "" }, T("Whole project")), ...data.parts.map((n) => h("option", { value: n }, `${T("Sub-project")} ${n}`))); sel.value = value || ""; return sel; };
  const line = (s, it) => {
    const text = h("span", { dir: "auto", class: "k-text" }, it.text);
    const src = h("span", { class: "muted small" }, ` — ${T(KNOWLEDGE_SOURCES[it.source] || AGENT_LABELS[it.source] || it.source)}`, it.task ? [" · ", itemLink(it.task)] : null, ` · ${shortDate(it.updated_at)}`);
    const edit = h("button", { class: "ghost small", "data-perm": "project.edit", title: T("Edit"), onclick: () => {
      const input = h("textarea", { rows: 2, dir: "auto" }); input.value = it.text;
      const level = data.multi ? levelPick(it.part) : null;
      const save = h("button", { class: "small", onclick: async () => { try { await api(`/projects/${pid}/knowledge/${it.id}`, { method: "PATCH", body: { text: input.value, ...(level ? { part: level.value } : {}) } }); again(); } catch (err) { fail(err); } } }, T("Save"));
      row.replaceChildren(input, h("div", { class: "row" }, level, save, h("button", { class: "ghost small", onclick: again }, T("Cancel"))));
    } }, "✎");
    const del = h("button", { class: "ghost small", "data-perm": "project.edit", title: T("Remove"), onclick: async () => {
      if (!confirm(T("Remove this line from the project knowledge?"))) return;
      try { await api(`/projects/${pid}/knowledge/${it.id}`, { method: "DELETE" }); again(); } catch (err) { fail(err); }
    } }, "✕");
    const row = h("li", { class: "k-line" }, text, src, " ", edit, del);
    return row;
  };
  const section = h("select", { "aria-label": T("Section") }, ...data.levels[0].sections.map((s) => h("option", { value: s.key }, T(s.label))));
  const addLevel = data.multi ? levelPick("") : null;
  const text = h("textarea", { rows: 2, dir: "auto", placeholder: T("One short sentence an agent must know, e.g. Database code lives in lib/data/database/"), "aria-label": T("New line") });
  const add = h("button", { "data-perm": "project.edit", onclick: async () => {
    try { await api(`/projects/${pid}/knowledge`, { method: "POST", body: { section: section.value, text: text.value, part: addLevel ? addLevel.value || null : null } }); again(); } catch (err) { fail(err); }
  } }, `+ ${T("Add")}`);
  const seed = h("button", { class: "ghost small", "data-perm": "project.edit", onclick: async () => {
    try { const r = await api(`/projects/${pid}/knowledge/seed`, { method: "POST" }); flash(msg, `${r.added} ${T("lines read from the code")}`, true); setTimeout(again, 800); } catch (err) { fail(err); }
  } }, T("Read from the code"));
  slot.replaceChildren(h("details", { class: "card knowledge", open: true },
    h("summary", {}, h("strong", {}, `🧠 ${T("Project knowledge")}`), h("span", { class: "muted small" }, ` · ${total} ${T("lines")}`)),
    h("p", { class: "muted" }, T("What every agent follows beyond its task: structure, database, standards, decisions and pitfalls. Developers add notes when their task is done (never from rejected work), reviewers add a rule when they reject the same mistake twice, and you can edit anything. It is written to AGENTS.md, CLAUDE.md, .cursor/rules, docs/ and .agent/ in the project folder.")),
    ...data.levels.map((lv) => h("div", { class: data.multi ? "k-level" : "" },
      data.multi ? h("h3", { class: "k-level-title" }, lv.part ? `📁 ${T("Sub-project")} ${lv.label} ` : `🏠 ${T("Whole project")} `, lv.part ? h("code", { class: "small" }, `${lv.folder}/`) : null) : null,
      ...lv.sections.map((s) => h("div", { class: "k-section" }, h(data.multi ? "h4" : "h3", {}, `${T(s.label)} `, h("span", { class: "muted small" }, String(s.items.length))),
        s.items.length ? h("ul", {}, ...s.items.map((it) => line(s, it))) : h("p", { class: "muted small" }, T("Nothing yet.")))))),
    h("div", { class: "k-add", "data-perm": "project.edit" }, h("div", { class: "row" }, addLevel, section, seed), text, h("div", { class: "row" }, add)), msg));
}

// The technology each part is built with: what the product is, the language, how it is tested and built.
function technologyCard(data, pid, several, again) {
  const msg = h("p", { role: "status" });
  const sections = data.parts.map((p) => {
    const pick = h("select", { "aria-label": `${T("Technology")} · ${p.name}` }, h("option", { value: "" }, T("Not chosen: the agents decide")),
      ...data.presets.map((x) => h("option", { value: x.key, disabled: x.status !== "ready" }, `${T(x.label)}${x.status === "ready" ? "" : ` (${T(x.status === "draft" ? "not built yet" : x.status)})`}`)));
    pick.value = p.stack.preset || "";
    const notes = h("textarea", { rows: 2, dir: "auto", placeholder: T("Your notes for the agents (optional), e.g. minimum Android version, packages, style"), "aria-label": `${T("Notes")} · ${p.name}` });
    notes.value = p.stack.notes || "";
    const about = h("div", { class: "muted small" });
    const startBox = h("div", {});
    const show = () => {
      const x = data.presets.find((y) => y.key === pick.value);
      about.replaceChildren(...(x ? [h("p", {}, T(x.summary)), h("ul", {}, ...x.rules.map((r) => h("li", {}, r))),
        h("p", {}, `${T("Tests")}: `, h("code", {}, x.test_command), x.build ? ` · ${T("Each version is built into")}: ${T(x.build)}` : "")] :
        [h("p", {}, T("With no technology chosen, each developer agent picks one, and a project can end up in several languages. Choose one before the agents write code."))]));
      startBox.replaceChildren(x && x.template && p.stack.preset === x.key ? startApp(p, pid, again) : "");
    };
    pick.addEventListener("change", show);
    show();
    const save = h("button", { "data-perm": "project.edit", onclick: async () => {
      if (p.stack.preset && pick.value !== p.stack.preset && !confirm(T("Change the technology? Code already written stays as it is; the agents write new code in the new technology."))) return;
      try { await api(`/projects/${pid}/code`, { method: "PUT", body: { stack: { [p.name]: { preset: pick.value, notes: notes.value } } } }); again(); }
      catch (err) { flash(msg, err.message, false); }
    } }, "Save");
    return h("div", { class: "stack tech-part" }, several ? h("h3", {}, `📁 ${p.name}`) : null, pick, about, notes, h("div", { class: "row" }, save), startBox,
      stackDescriber(pid, "", data.presets.filter((x) => x.status !== "ready"), again));
  });
  return h("div", { class: "card" }, h("h2", {}, "Technology"),
    h("p", { class: "muted" }, T("What the project is built as (a mobile app, a website, a service) and with what. Every agent that analyses, plans, writes, reviews or tests code follows it, and each version is built into what you ship (for a mobile app, the APK).")),
    ...sections, msg);
}

// Sub-projects the analysis proposed (its Solution Architect): you add or dismiss each one.
function proposalsBlock(data, pid, again) {
  if (!data.proposals || !data.proposals.length) return null;
  const msg = h("p", { class: "small", role: "status" });
  return h("div", { class: "proposals" }, h("h3", {}, `💡 ${T("Proposed by the analysis")}`),
    ...data.proposals.map((p) => h("div", { class: "card proposal" },
      h("div", { class: "row" }, h("strong", {}, p.name), h("span", { class: "chip" }, p.requirement), p.technology ? h("span", { class: "muted small" }, p.technology) : null),
      h("p", { dir: "auto" }, p.description), h("p", { class: "muted small", dir: "auto" }, `${T("Why")}: ${p.reason}`),
      h("div", { class: "row", "data-perm": "project.edit" },
        h("button", { class: "small", onclick: async () => {
          if (data.layout === "simple" && !confirm(T("Adding it expands the project folder: the current code moves into its own sub-project folder, with all its history."))) return;
          try { const r = await api(`/projects/${pid}/sub-projects/${encodeURIComponent(p.name)}/accept`, { method: "POST" }); flash(msg, `${T("Added")} ${r.added}${r.tasks_moved.length ? ` · ${T("tasks moved to it")}: ${r.tasks_moved.join(", ")}` : ""}`, true); setTimeout(again, 900); }
          catch (err) { flash(msg, err.message, false); } } }, `+ ${T("Add this sub-project")}`),
        h("button", { class: "ghost small", onclick: async () => { try { await api(`/projects/${pid}/sub-projects/${encodeURIComponent(p.name)}/dismiss`, { method: "POST" }); again(); } catch (err) { flash(msg, err.message, false); } } }, T("Dismiss"))))),
    msg);
}

// Start the app from the technology's template, on develop (and remove code written for another technology).
function startApp(p, pid, again) {
  const top = (p.repository && p.repository.top) || [];
  const boxes = top.map((name) => [name, h("input", { type: "checkbox", value: name, style: "width:auto" })]);
  const msg = h("p", { class: "small", role: "status" });
  const go = h("button", { "data-perm": "project.edit", onclick: async () => {
    const remove = boxes.filter(([, c]) => c.checked).map(([n]) => n);
    if (!confirm(`${T("Start the app on develop?")}${remove.length ? `\n${T("Remove")}: ${remove.join(", ")}` : ""}`)) return;
    go.disabled = true; flash(msg, T("Starting the app… (a minute or two)"), true);
    try { const r = await api(`/projects/${pid}/code/start-app`, { method: "POST", body: { part: p.name, remove } });
      flash(msg, `${T("Done")}: ${r.commit.slice(0, 8)} · ${r.added} ${T("files added")}${r.removed.length ? ` · ${T("removed")} ${r.removed.join(", ")}` : ""}`, true); setTimeout(again, 1500); }
    catch (err) { go.disabled = false; flash(msg, err.message, false); }
  } }, `🚀 ${T("Start the app from the template")}`);
  return h("details", { class: "start-app" }, h("summary", {}, T("Start the app (once, before the first code task)")),
    h("p", { class: "muted small" }, T("Makes the empty app the technology expects (for Flutter: flutter create, Android only) and commits it on develop, where the next tasks start. Tick the files written earlier for another technology to remove them in the same commit.")),
    top.length ? h("div", { class: "row wrap" }, ...boxes.map(([n, c]) => h("label", { class: "row small" }, c, h("code", {}, n)))) : null,
    h("div", { class: "row" }, go), msg);
}

// The sub-project a task works in, on its card (only when the project has several).
function partForm(t, again) {
  if (!t.part) return null;
  const pick = h("select", { "aria-label": `${T("Sub-project of")} ${t.key}` }, ...t.part.choices.map((c) => h("option", { value: c }, c)));
  pick.value = t.part.current;
  const msg = h("span", { class: "small", role: "status" });
  pick.addEventListener("change", async () => {
    try { await api(`/projects/${state.project.id}/tasks/${t.key}/part`, { method: "PUT", body: { part: pick.value } }); again(); }
    catch (err) { pick.value = t.part.current; flash(msg, err.message, false); }
  });
  return h("label", { class: "row small part-pick", "data-perm": "agents.run" }, `📁 ${T("Sub-project")}`, pick, msg);
}

// --- Releases: versions of the project, as real code in Git and files in the project folder -----------------------
async function renderReleases(body) {
  const view = state.view;
  const pid = state.project.id;
  const [data, features] = await Promise.all([api(`/projects/${pid}/versions`), api(`/projects/${pid}/backlog`)]);
  if (view !== state.view) return;
  const again = () => renderReleases(body);
  const waiting = new Set(data.releasable.map((t) => t.key));
  const versionOf = {};
  for (const v of data.versions) if (v.status === "ready") for (const k of v.task_keys) versionOf[k] = v.name;
  const f = data.folders;
  const where = h("div", { class: "card" }, h("h2", {}, "Project code"),
    h("p", {}, `${T("Current version")}: `, data.current ? h("strong", {}, data.current) : h("span", { class: "muted" }, T("none yet"))),
    h("table", { class: "compact" }, h("tbody", {},
      ...[["Source code (Git: develop, main, tags)", f.workspace], ["Versions' files", f.releases], [f.mode === "direct" ? "Development repository (the workspace itself)" : "Agents' copy (Docker volume)", f.repository],
          ...(f.host_folder ? [["On this computer", f.host_folder]] : [])].map(([k, v]) => h("tr", {}, h("th", {}, T(k)), h("td", {}, h("code", {}, v)))))),
    h("p", { class: "muted small" }, T("A version starts from the previous one (main) and adds the changes made by hand on develop, then the chosen done tasks in dependency order (each task's change as it was merged into its sprint), with HOW-TO-RUN.md. main moves to it, it is tagged vN in Git and merged back into develop, and its files are kept in releases/<version>.")),
    h("button", { class: "ghost small", onclick: () => openProject(state.project, "code") }, `⚙ ${T("Code & run")}`));
  // making a version
  let chosen = [];
  const count = h("div", { class: "row wrap pick-total" });
  const picker = backlogPicker(features, (tasks) => { chosen = tasks; count.replaceChildren(h("span", { class: "chip" }, `${tasks.length} ${T("tasks")}`)); },
    (t) => waiting.has(t.key), (t) => versionOf[t.key] || T(t.status.replace(/_/g, " ")));
  const name = h("input", { placeholder: `${T("Name (optional)")}: v${(data.versions[0]?.number || 0) + 1}`, maxlength: "80" });
  const notes = h("textarea", { rows: "2", placeholder: T("Release notes (optional)"), dir: "auto" });
  const msg = h("div", { role: "status" });
  const make = h("button", { "data-perm": "releases.manage", onclick: async () => {
    if (!chosen.length) return flash(msg, T("Choose at least one done task"), false);
    make.disabled = true;
    try { const v = await api(`/projects/${pid}/versions`, { method: "POST", body: { name: name.value.trim(), notes: notes.value.trim(), task_keys: chosen.map((t) => t.key) } });
      flash(msg, `${T("Making")} ${v.name}…`, true); setTimeout(again, 800); }
    catch (err) { make.disabled = false; flash(msg, err.message, false); }
  } }, "Make the version");
  const sprintKeys = [...new Set(data.releasable.map((t) => t.sprint).filter(Boolean))];
  const create = h("details", { class: "card", open: data.releasable.length > 0 && !data.versions.length }, h("summary", {}, h("strong", {}, T("Make a new version")),
      h("span", { class: "muted small" }, ` — ${data.releasable.length} ${T("done tasks are in no version yet")}`)),
    data.releasable.length ? h("div", { class: "stack" },
      sprintKeys.length ? h("div", { class: "row wrap" }, h("span", { class: "muted small" }, T("A whole sprint:")), ...sprintKeys.map((k) => h("button", { class: "ghost small", "data-perm": "releases.manage", onclick: async (ev) => {
        ev.currentTarget.disabled = true;
        try { await api(`/projects/${pid}/versions`, { method: "POST", body: { sprint_keys: [k] } }); setTimeout(again, 800); } catch (err) { flash(msg, err.message, false); }
      } }, `${T("Release")} ${k}`))) : null,
      h("p", { class: "muted small" }, T("Or choose epics, stories or tasks (done ones not in a version yet; tasks they depend on are added).")),
      picker, count, h("label", {}, T("Name"), name), h("label", {}, T("Notes"), notes), make, msg)
      : h("p", { class: "muted" }, T("No done task is waiting for a version: finish tasks in a sprint first.")));
  const versionCard = (v) => h("div", { class: `card version-card ${v.status}` },
    h("div", { class: "row" }, h("h3", { style: "flex:1" }, `📦 ${v.name}`), statusBadge(v.status), v.base ? h("span", { class: "muted small" }, `${T("from")} ${v.base}`) : h("span", { class: "muted small" }, T("first version")),
      h("span", { class: "muted small" }, `${new Date(v.created_at).toLocaleString()} · ${v.created_by}`),
      v.status === "ready" ? h("button", { class: "ghost small", title: T("The version's files with HOW-TO-RUN.md, to share or deploy it on its own"), onclick: () => download(`/versions/${v.id}/download`, `${v.name}.zip`) }, `↓ ${T("Download")}`) : null,
      v.status === "ready" ? h("button", { class: "ghost small", title: T("The version with its Git history: git clone <file>.bundle"), onclick: () => download(`/versions/${v.id}/bundle`, `${v.name}.bundle`) }, `↓ ${T("Git bundle")}`) : null),
    buildLine(v, again),
    v.notes ? h("p", { dir: "auto" }, v.notes) : null,
    v.error ? h("p", { class: "error" }, v.error) : null,
    v.commit ? h("p", { class: "muted small" }, `${T("Commit")} `, h("code", {}, v.commit.slice(0, 12)), ` · ${T("tag")} `, h("code", {}, v.tag), v.snapshot_path ? [" · ", h("code", {}, v.snapshot_path)] : null) : null,
    h("ul", { class: "version-contents" }, ...v.contents.map((e) => h("li", {}, h("span", { class: "chip epic-chip" }, T("Epic")), " ", itemLink(e.key), " ", h("span", { dir: "auto" }, e.title),
      h("ul", {}, ...e.stories.map((s) => h("li", {}, h("span", { class: "chip story-chip" }, T("Story")), " ", itemLink(s.key), " ", h("span", { dir: "auto" }, s.title),
        h("div", { class: "small" }, ...s.tasks.flatMap((t, i) => [i ? ", " : "", itemLink(t.key), ` ${t.title}`])))))))),
    v.chosen?.added_dependencies?.length ? h("p", { class: "muted small" }, `${T("Added because chosen tasks depend on them")}: ${v.chosen.added_dependencies.join(", ")}`) : null,
    v.log.length ? h("details", { open: v.status !== "ready" }, h("summary", { class: "small" }, T("How it was made")),
      h("pre", { class: "console" }, ...v.log.map((l) => h("div", { class: `cl ${l.stream}` }, h("span", { class: "tx" }, l.text))))) : null);
  body.replaceChildren(where, create, h("h2", {}, `${T("Versions")} (${data.versions.length})`),
    ...(data.versions.length ? data.versions.map(versionCard) : [h("p", { class: "muted" }, T("No version yet. Run a sprint (it can make a version when it finishes), or make one here from done tasks."))]));
  if (data.versions.some((v) => v.status === "building" || v.build?.status === "building")) poll(again, 3000);
}

// A version built into what is shipped (a Flutter app: the APK): its state, the file, build again.
function buildLine(v, again) {
  if (v.status !== "ready" || (!v.build && !v.can_build)) return null;
  const b = v.build || { status: "none", parts: {} };
  const msg = h("span", { class: "small", role: "status" });
  const files = Object.entries(b.parts || {}).filter(([, p]) => p.status === "ready").map(([part, p]) =>
    h("button", { class: "small", title: T("Install it on an Android phone (allow installing from this source)"), onclick: () => download(`/versions/${v.id}/app?part=${encodeURIComponent(part)}`, p.file) },
      `📱 ${T("Download the app")} · ${p.file} (${(p.size / 1048576).toFixed(1)} MB)`));
  const errors = Object.values(b.parts || {}).filter((p) => p.status === "failed" && p.error).map((p) => h("div", { class: "error small" }, p.error));
  const rebuild = v.can_build && b.status !== "building" ? h("button", { class: "ghost small", "data-perm": "releases.manage", onclick: async (ev) => {
    ev.currentTarget.disabled = true;
    try { await api(`/versions/${v.id}/build`, { method: "POST" }); setTimeout(again, 500); } catch (err) { flash(msg, err.message, false); }
  } }, b.status === "none" ? `🔨 ${T("Build the app")}` : `🔨 ${T("Build again")}`) : null;
  const label = { building: `⏳ ${T("Building the app… (several minutes)")}`, ready: `✔ ${T("App built")}`, failed: `✖ ${T("The app was not built")}`, none: T("Not built yet") }[b.status] || b.status;
  return h("div", { class: "build-line" }, h("div", { class: "row wrap" }, h("strong", {}, label), ...files, rebuild, msg), ...errors);
}

async function renderPlans(body) {
  const view = state.view;
  const pid = state.project.id;
  const data = await api(`/projects/${pid}/delivery-plan`);
  if (view !== state.view) return;
  const again = () => renderPlans(body);
  const run = data.latest_run;
  const running = run && ["queued", "running"].includes(run.status);
  const plannable = data.requirements.filter((c) => c.plannable);
  const chooser = modelChooser(PLAN_AGENTS);
  const feedback = h("textarea", { rows: "2", dir: "auto", placeholder: "Anything the planners should take into account (optional)", "aria-label": "Planning notes" });
  const msg = h("p", { class: "error", role: "alert" });
  const capacity = h("input", { type: "number", min: "1", max: "500", style: "width:6rem", "aria-label": "Sprint capacity (points)" });
  capacity.value = String(data.current?.sprint_capacity || data.sprint_capacity || 20);
  const intro = h("div", { class: "card" }, h("h2", {}, "Delivery plan"),
    h("p", { class: "muted" }, "The Delivery Planner takes the ready epics, stories and tasks from the Backlog and plans phases of epics, each with suggested sprints: tasks in order (what they depend on first, then priority), grouped within the sprint capacity. The Requirements Learner first reads every requirement's analysis history and what was delivered so far. When you approve, sprints take their tasks from the active phase."),
    h("div", { class: "row" }, h("span", {}, `${T("Requirements")}: ${plannable.length} ${T("analysed")} / ${data.requirements.length}`),
      h("button", { class: "ghost small", onclick: () => openProject(state.project, "backlog") }, "Open the backlog")),
    plannable.length ? null : h("p", { class: "warn" }, "Approve at least one requirement analysis first; only analysed requirements are planned."),
    h("div", { "data-perm": "agents.run" }, chooser.element, h("label", { class: "row" }, T("Sprint capacity (points)"), capacity), feedback, msg,
      h("button", { disabled: running || !plannable.length, onclick: async () => {
        try { await api(`/projects/${pid}/delivery-plan/generate`, { method: "POST", body: { models: chooser.read(), feedback: feedback.value || null, sprint_capacity: Number(capacity.value) || null } }); again(); }
        catch (err) { flash(msg, err.message, false); }
      } }, data.current || run ? "Re-plan delivery" : "Plan delivery")));
  const parts = [intro];
  if (data.current) {
    parts.push(planView(data.current, T("Current plan"), (p) => p.status !== "active" ? null : h("div", { class: "row" },
      h("button", { class: "secondary small", "data-perm": "sprints.manage", onclick: () => openProject(state.project, "sprints") }, "Plan a sprint for this phase"),
      h("button", { class: "ghost small", "data-perm": "sprints.manage", onclick: async () => {
        if (!confirm(T("Mark this phase done? The next phase becomes active."))) return;
        try { await api(`/projects/${pid}/delivery-phases/${p.key}/complete`, { method: "POST" }); again(); } catch (err) { alert(err.message); }
      } }, "Complete phase"))));
    parts.push(insightsTable(data.current.insights));
  }
  parts.push(customPhaseCard(pid, data.current, again));
  if (run) {
    var planPipe = renderPipeline(run, again, `/delivery-runs/${run.id}`);
    parts.push(planPipe, consoleView(run.id, running));
    if (run.status === "failed") parts.push(h("div", { class: "card" }, h("p", { class: "error" }, run.error)));
    if (run.status === "awaiting_approval" && data.latest_plan) {
      parts.push(planView(data.latest_plan, T("Proposed plan")), insightsTable(data.latest_plan.insights),
        renderDecision(run, body, { onDone: () => { refreshApprovalCount(); again(); } }));
    }
  }
  body.replaceChildren(...parts.filter(Boolean));
  if (running) livePipeline(planPipe, async () => (await api(`/projects/${pid}/delivery-plan`)).latest_run, again, again, `/delivery-runs/${run.id}`);
}

async function renderSprints(body, notice) {
  const view = state.view;
  const pid = state.project.id;
  const [data, board, bugs, rels] = await Promise.all([api(`/projects/${pid}/sprints`), api(`/projects/${pid}/board`),
    api(`/projects/${pid}/bugs`), api(`/projects/${pid}/releases`)]);
  if (view !== state.view) return;
  const again = (n) => renderSprints(body, n);
  const open = data.sprints.filter((s) => ["planning", "proposed"].includes(s.status));
  const plan = await api(`/projects/${pid}/delivery-plan`).catch(() => null);
  const active = plan?.current?.phases.find((p) => p.status === "active");
  const phaseBanner = active ? h("div", { class: "banner" }, h("strong", {}, `${active.key} · `), h("span", { dir: "auto" }, active.name), " — ",
    T("sprint planning takes the tasks of"), " ", active.requirements.map((r) => r.key).join(", "), " ",
    h("button", { class: "ghost small", onclick: () => openProject(state.project, "plans") }, "Delivery plan")) : null;
  const parts = [notice || null, phaseBanner, planCard(data, open.length > 0, again), customSprintCard(pid, plan?.sprint_capacity, again), ...open.map((s) => proposalCard(s, again))];
  const runState = board.sprint ? await api(`/sprints/${board.sprint.id}/run`).catch(() => null) : null;
  if (view !== state.view) return;
  if (board.sprint) parts.push(sprintRunCard(board.sprint, runState, again), boardCard(board, again));
  if (bugs.length) parts.push(bugsCard(bugs));
  const releasable = data.sprints.filter((x) => ["active", "completed"].includes(x.status) && x.done_points > 0);
  if (releasable.length || rels.length) parts.push(await releasesCard(releasable, rels, again));
  const past = data.sprints.filter((s) => ["completed", "cancelled"].includes(s.status));
  if (past.length) parts.push(h("div", { class: "card" }, h("h3", {}, "Previous sprints"), h("table", {},
    h("thead", {}, h("tr", {}, ...["Sprint", "Status", "Goal", "Done / planned points", ""].map((x) => h("th", {}, x)))),
    h("tbody", {}, ...past.map((s) => h("tr", {}, h("td", {}, sprintTitle(s)), h("td", {}, statusBadge(s.status)),
      h("td", {}, s.goal || "–"), h("td", {}, `${s.done_points} / ${s.planned_points}`),
      h("td", {}, h("button", { class: "ghost small danger-text", "data-perm": "sprints.manage", onclick: () => deleteSprint(s, again) }, `🗑 ${T("Delete")}`))))))));
  body.replaceChildren(...parts.filter(Boolean));
  const busy = (t) => (t.execution && ["queued", "running"].includes(t.execution.status)) ||
    Object.values(t.quality.review).includes("running") || (t.quality.test && ["queued", "running"].includes(t.quality.test.status));
  const working = board.columns.some((c) => c.tasks.some(busy));
  const releasing = rels.some((r) => ["preparing", "publishing", "merging", "checks_pending"].includes(r.status));
  const running = runState?.run && ["running", "stopping"].includes(runState.run.status);
  // refresh while agents work, but not while the owner is typing or choosing in a form here
  const refresh = () => { if (!body.isConnected) return;
    const busyHere = body.contains(document.activeElement) && ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName) || body.querySelector("details.assign-form[open], details.run-options[open]");
    if (busyHere) poll(refresh, 2000); else renderSprints(body); };
  if (running || working || releasing || open.some((s) => s.plan && ["queued", "running"].includes(s.plan.status))) poll(refresh, running ? 2500 : 1500);
}

function planCard(data, busy, again) {
  const points = data.candidates.reduce((n, t) => n + t.points, 0);
  const name = h("input", { placeholder: "Sprint name (optional)", "aria-label": "Sprint name" });
  const capacity = h("input", { type: "number", min: 1, max: 500, value: data.velocity || 20, "aria-label": "Capacity (points)" });
  const length = h("input", { type: "number", min: 1, max: 60, value: 10, "aria-label": "Length (days)" });
  const chooser = modelChooser(["scrum_master"]);
  const msg = h("p", { class: "error", role: "alert" });
  const rows = data.candidates.map((t) => h("tr", {}, h("td", {}, `${t.key} ${t.title}`), h("td", {}, t.story), h("td", {}, taskType(t.type)),
    h("td", {}, t.points), h("td", {}, t.blocked_by.join(", ") || "–")));
  return h("div", { class: "card" }, h("h2", {}, "Plan the next sprint"),
    h("p", { class: "muted" }, "The Scrum Master picks tasks from the approved backlog that fit the capacity, keeps dependencies together, explains every task it leaves out and names the risks. You approve the plan; then its tasks become Ready."),
    h("p", {}, `Approved backlog: ${data.candidates.length} tasks · ${points} points`,
      data.velocity ? ` · ${T("Previous velocity")}: ${data.velocity}` : ""),
    data.candidates.length ? h("details", {}, h("summary", {}, "Backlog tasks"), h("table", {},
      h("thead", {}, h("tr", {}, ...["Task", "Story", "Type", "Pts", "Waits for"].map((x) => h("th", {}, x)))), h("tbody", {}, ...rows)))
      : h("p", { class: "muted" }, "Nothing to plan: approve a requirement's analysis first; its tasks land in the backlog."),
    h("div", { class: "row" }, h("label", {}, "Name", name), h("label", {}, "Capacity (points)", capacity), h("label", {}, "Length (days)", length)),
    chooser.element, msg,
    h("button", { disabled: busy || !data.candidates.length, "data-perm": "sprints.manage", onclick: async () => {
      try {
        await api(`/projects/${state.project.id}/sprints/plan`, { method: "POST", body: { name: name.value || null,
          capacity_points: Number(capacity.value), length_days: Number(length.value), models: chooser.read() } });
        again();
      } catch (err) { flash(msg, err.message, false); }
    } }, "Ask the Scrum Master to plan"),
    busy ? h("p", { class: "muted" }, "A sprint plan is waiting for your decision.") : null);
}

function proposalCard(s, again) {
  const p = s.plan || {};
  const out = p.output;
  const card = h("div", { class: "card" }, h("div", { class: "row" }, h("h2", { style: "flex:1" }, sprintTitle(s)),
    statusBadge(p.status === "awaiting_approval" ? "proposed" : p.status || s.status), byBadge(p.produced_by),
    ["queued", "running"].includes(p.status) ? null : h("button", { class: "ghost small danger-text", "data-perm": "sprints.manage", onclick: () => deleteSprint(s, again) }, `🗑 ${T("Delete sprint")}`)),
    p.feedback ? h("p", { class: "muted" }, `Re-planned with your feedback: “${p.feedback}”`) : null);
  if (["queued", "running"].includes(p.status)) { card.append(h("p", { class: "muted" }, "The Scrum Master is planning…")); return card; }
  if (p.status === "failed") {
    const msg = h("p", { class: "error", role: "alert" }, p.error);
    card.append(msg, h("button", { "data-perm": "sprints.manage", onclick: async () => {
      try { await api(`/sprints/${s.id}/replan`, { method: "POST" }); again(); } catch (err) { flash(msg, err.message, false); }
    } }, "Plan again"));
    return card;
  }
  if (!out) return card;
  card.append(...[h("h3", {}, "Sprint goal"), h("p", {}, out.goal),
    h("p", {}, `${p.points} / ${s.capacity_points} ${T("points")} · ${s.length_days} ${T("days")}`),
    h("h3", {}, "Selected tasks"), h("p", {}, ...p.selected.map((k) => h("span", { class: "chip" }, k))),
    h("h3", {}, "Why this selection"), h("p", {}, out.rationale),
    out.excluded.length ? h("details", {}, h("summary", {}, `Left out (${out.excluded.length})`),
      h("ul", {}, ...out.excluded.map((e) => h("li", {}, h("strong", {}, e.task_key), " — ", e.reason)))) : null,
    out.risks.length ? h("div", {}, h("h3", {}, "Risks"), h("ul", {}, ...out.risks.map((r) => h("li", {}, r)))) : null].filter(Boolean));
  if (p.approval_id) {
    card.append(renderDecision({ approval_id: p.approval_id }, null, { onDone: (result) => {
      const notReady = (result && result.not_ready) || [];
      again(notReady.length ? h("div", { class: "card warn-box" }, h("strong", {}, "Some tasks stay in the backlog: they do not meet the Definition of Ready"),
        h("ul", {}, ...notReady.map((x) => h("li", {}, `${x.task}: ${x.problems.map(T).join("; ")}`)))) : null);
    } }));
  }
  return card;
}

// --- running the sprint with the agents -------------------------------------------------------------------------
const DEV_AGENTS_UI = [["backend_developer", "Backend Developer"], ["frontend_developer", "Frontend Developer"]];
const SPRINT_AGENTS_UI = ["backend_developer", "frontend_developer", "code_reviewer", "security_reviewer", "ux_reviewer", "tester"];

// Delete a sprint (tasks not done go back to the backlog); asks again when done tasks are in no version yet.
async function deleteSprint(s, again, msg) {
  if (!confirm(`${T("Delete")} ${s.key}? ${T("Its tasks that are not done go back to the backlog and its branches are removed.")}`)) return;
  const done = (r) => again(h("div", { class: "banner" }, `${T("Deleted")} ${r.deleted}.`, r.back_to_backlog.length ? ` ${T("Back to the backlog")}: ${r.back_to_backlog.join(", ")}.` : "",
    r.kept_done.length ? ` ${T("Kept done (their code is in a version)")}: ${r.kept_done.join(", ")}.` : ""));
  try { done(await api(`/sprints/${s.id}`, { method: "DELETE" })); }
  catch (err) {
    if (/would lose it/.test(err.message) && confirm(`${err.message}\n\n${T("Delete anyway?")}`)) {
      try { done(await api(`/sprints/${s.id}?force=true`, { method: "DELETE" })); } catch (e2) { msg ? flash(msg, e2.message, false) : alert(e2.message); }
    } else if (!/would lose it/.test(err.message)) { msg ? flash(msg, err.message, false) : alert(err.message); }
  }
}

function sprintRunCard(s, rs, again) {
  const run = rs?.run;
  const live = run && ["running", "stopping"].includes(run.status);
  const msg = h("span", { class: "small", role: "status" });
  const call = (path, body, ask) => async (ev) => {
    if (ask && !confirm(T(ask))) return;
    ev.currentTarget.disabled = true;
    try { await api(path, { method: "POST", body }); again(); } catch (err) { ev.currentTarget.disabled = false; flash(msg, err.message, false); }
  };
  const chooser = modelChooser(SPRINT_AGENTS_UI);
  const saved = rs?.sprint?.models || {};
  const makeVersion = h("input", { type: "checkbox", checked: true, style: "width:auto" });
  const parallel = h("select", { "aria-label": T("How cards run") }, h("option", { value: "one" }, T("One card at a time (each through development, review and testing before the next)")),
    h("option", { value: "parallel" }, T("Independent cards at the same time")));
  const pauseEach = h("input", { type: "checkbox", style: "width:auto" });
  const runBody = (extra = {}) => ({ models: chooser.read(), make_version: makeVersion.checked, parallel: parallel.value === "parallel", pause_each: pauseEach.checked, ...extra });
  const canStart = !run || ["succeeded", "superseded"].includes(run.status);
  const canResume = run && ["paused", "waiting", "failed"].includes(run.status);
  const startButton = canStart ? h("button", { "data-perm": "agents.run", onclick: (ev) => call(`/sprints/${s.id}/run`, runBody())(ev) }, `▶ ${T("Run the sprint")}`) : null;
  const pausedForNext = run?.status === "paused" && run.pause_each && !/Stopped by/.test(run.message || "");
  const plan = rs?.plan || [];
  return h("div", { class: "card sprint-run" },
    h("div", { class: "row" }, h("h2", { style: "flex:1" }, `${T("Sprint run")} · ${s.key}`), run ? statusBadge(run.status) : h("span", { class: "muted small" }, T("not run yet")),
      startButton,
      live ? h("button", { class: "danger", "data-perm": "agents.run", onclick: call(`/sprints/${s.id}/run/stop`) }, `⏸ ${T("Stop")}`) : null,
      canResume ? h("button", { "data-perm": "agents.run", onclick: call(`/sprints/${s.id}/run/resume`) }, pausedForNext ? `▶ ${T("Next card")}` : `▶ ${T("Resume")}`) : null,
      h("button", { class: "ghost", title: T("Do the sprint's remaining tasks yourself with Claude Code, in the project folder"), onclick: () => showClaudePrompt(`/sprints/${s.id}/claude-prompt`, `${T("Prompt for Claude Code")} · ${s.key}`) }, `🧑‍💻 ${T("Prompt for Claude Code")}`),
      !live ? h("button", { class: "ghost danger-text", "data-perm": "sprints.manage", onclick: () => deleteSprint(s, again, msg) }, `🗑 ${T("Delete sprint")}`) : null,
      !live ? h("button", { class: "ghost", "data-perm": "sprints.manage", onclick: call(`/sprints/${s.id}/restart`, undefined,
        "Restart the sprint from scratch? Every task goes back to Ready, its branches are removed and the sprint's code starts again from develop.") }, `↺ ${T("Restart from scratch")}`) : null),
    h("p", { class: "muted small" }, T("The agents take the tasks in dependency order: a task starts when the tasks it depends on are done and merged, so it is built on their code. Independent tasks run at the same time. Each task goes through development, code review and testing.")),
    run?.message ? h("p", { class: run.status === "waiting" || run.status === "failed" ? "warn" : "muted" }, run.message) : null,
    canStart ? h("details", { class: "run-options", open: true }, h("summary", {}, T("Models and options for this sprint")),
      h("p", { class: "muted small" }, T("Every agent working on the sprint's tasks uses these models: the developers (also when they fix a reported bug), the reviewers and the Tester. A model chosen on a task's card wins for that task.")),
      chooser.element, h("label", {}, T("How cards run"), parallel), h("label", { class: "row" }, pauseEach, T("Pause after each card, to check it before the next")),
      h("label", { class: "row" }, makeVersion, T("Make a new version of the project when every task is done"))) : null,
    !canStart && saved.default ? h("p", { class: "muted small" }, `${T("Models of this sprint")}: `, modelText(saved.default.model),
      Object.keys(saved.agents || {}).length ? ` · ${Object.entries(saved.agents).map(([k, c]) => `${T(AGENT_NAMES[k] || k)}: ${c.model}`).join(", ")}` : "") : null,
    plan.length ? h("details", { class: "run-order", open: !run }, h("summary", {}, `${T("Order")} (${plan.length} ${T("tasks")})`),
      h("ol", { class: "run-plan" }, ...plan.map((t) => h("li", {}, h("div", { class: "row wrap" }, itemLink(t.key), h("span", { dir: "auto" }, t.title), statusBadge(t.status),
        h("span", { class: "muted small" }, `🤖 ${t.agent_label ? T(t.agent_label) : T("no agent")}${t.assigned ? ` (${T("assigned")})` : ""}`), t.model ? modelText(t.model) : null,
        t.waits_for.length ? h("span", { class: "small warn" }, `${T("waits for")} ${t.waits_for.join(", ")}`) : null,
        t.same_files_as ? h("span", { class: "small warn", title: `${T("Both change")}: ${t.same_files_as.files.join(", ")}` },
          `⏸ ${T("waits for")} ${t.same_files_as.by} (${T("same files")})`) : null,
        t.part ? h("span", { class: "chip small", title: T("Sub-project") }, `📁 ${t.part}`) : null,
        t.started_at ? h("span", { class: "muted small card-time", title: `${T("Started")} ${new Date(t.started_at).toLocaleString()}${t.finished_at ? ` · ${T("Finished")} ${new Date(t.finished_at).toLocaleString()}` : ""}` },
          `🕒 ${new Date(t.started_at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`,
          t.finished_at ? `–${new Date(t.finished_at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}` : "",
          ` · ⏱ ${duration(t.seconds)}${t.finished_at ? "" : ` ${T("so far")}`}`) : null,
        !live && ["ready", "in_progress", "bug_reported"].includes(t.status) && !t.waits_for.length && t.agent
          ? h("button", { class: "small ghost", "data-perm": "agents.run", title: T("Run only this card through development, review and testing"),
              onclick: (ev) => call(`/sprints/${s.id}/run`, runBody({ only: [t.key], make_version: false }))(ev) }, `▶ ${T("Run this card")}`) : null,
        !["done", "cancelled"].includes(t.status) ? h("button", { class: "small ghost", title: T("Do this task yourself with Claude Code, in the project folder"),
          onclick: () => showClaudePrompt(`/projects/${state.project.id}/tasks/${t.key}/claude-prompt`, `${T("Prompt for Claude Code")} · ${t.key}`) }, "🧑‍💻") : null),
        t.agents.length ? h("div", { class: "card-agents" }, ...t.agents.map((a) => h("button", { type: "button", class: `agent-chip ${a.status}`, title: T("Open its input and output"),
          onclick: () => showAgentRun(a.agent_run_id) }, T(AGENT_NAMES[a.agent_key] || a.agent_key), " · ", modelText(a.model || "–"),
          ` · ${T(a.status)}${a.seconds !== null ? ` · ${duration(a.seconds)}` : ""}`))) : null)))) : null,
    run ? consoleView(run.id, live) : null, msg);
}

// Who implements a task: a developer agent and a model, chosen on its card.
function agentForm(t, again) {
  const c = t.agent_choice || {};
  const agent = h("select", { "aria-label": `${T("Agent for")} ${t.key}` }, h("option", { value: "" }, T("By task type")), ...DEV_AGENTS_UI.map(([k, l]) => h("option", { value: k }, T(l))));
  agent.value = c.agent || "";
  const model = tintSelect(h("select", { "aria-label": `${T("Model for")} ${t.key}` }, ...modelOptions(true)));
  if (c.provider) model.value = `${c.provider}|${c.model}`;
  const effort = effortSelect();
  if (c.effort) effort.value = c.effort;
  const msg = h("span", { class: "small", role: "status" });
  const save = async (body) => { try { await api(`/projects/${state.project.id}/tasks/${t.key}/agent`, { method: "PUT", body }); again(); } catch (err) { flash(msg, err.message, false); } };
  const label = t.sprint_agent ? T(AGENT_NAMES[t.sprint_agent] || t.sprint_agent) : T("no agent");
  return h("details", { class: "assign-form", "data-perm": "agents.run" },
    h("summary", { class: "small" }, `🤖 ${label}`, c.model ? h("span", {}, " · ", modelText(c.model)) : null, c.agent || c.model ? "" : h("span", { class: "muted" }, ` (${T("default")})`)),
    h("label", {}, T("Agent"), agent), h("label", {}, T("Model"), model), h("label", {}, T("Effort"), effort),
    h("div", { class: "row" }, h("button", { class: "small", onclick: () => { const m = readChoice(model, effort); save({ agent: agent.value || null, ...(m || {}) }); } }, "Save"),
      h("button", { class: "ghost small", onclick: () => save({}) }, "Use the defaults"), msg));
}

// Dropping a card on a column moves the task there (asking for a note or the test result when the move needs one).
let draggedTask = null;
async function moveByDrop(t, to, msg, again) {
  if (to === t.status) return;
  if (!t.allowed.includes(to)) { flash(msg, `${t.key}: ${T("cannot move from")} ${T(t.status.replace(/_/g, " "))} ${T("to")} ${T(to.replace(/_/g, " "))}`, false); return; }
  const body = { to };
  if (NOTE_MOVES.includes(to)) { const note = prompt(`${t.key} → ${T(to.replace(/_/g, " "))}: ${T("a note is needed")}`); if (!note || !note.trim()) return; body.note = note.trim(); }
  if (to === "done") { if (!confirm(T("Did the tests pass?"))) return; body.evidence = { tests_passed: true }; }
  if (to === "in_progress" && !t.assignee) {
    const who = prompt(`${t.key}: ${T("who works on it? (an agent or a person)")}`, t.sprint_agent || "");
    if (!who || !who.trim()) return;
    body.assignee = who.trim();
  }
  try { await api(`/projects/${state.project.id}/tasks/${t.key}/transition`, { method: "POST", body }); again(); }
  catch (err) { let text = err.message; try { const d = JSON.parse(text); text = d.problems ? d.problems.map(T).join(" · ") : d.message || text; } catch {} flash(msg, `${t.key}: ${text}`, false); }
}

function boardCard(board, again) {
  const s = board.sprint;
  const msg = h("p", { class: "error", role: "alert" });
  const act = (path, label, cls) => h("button", { class: cls, onclick: async () => {
    try { const r = await api(path, { method: "POST" }); again(r.returned_to_backlog?.length ? h("p", { class: "banner" },
      `${T("Returned to the backlog")}: ${r.returned_to_backlog.join(", ")}`) : null); } catch (err) { flash(msg, err.message, false); }
  } }, label);
  const head = h("div", { class: "row" }, h("h2", { style: "flex:1" }, `${T("Board")} · ${sprintTitle(s)}`), statusBadge(s.status),
    s.status === "approved" ? gate("sprints.manage", act(`/sprints/${s.id}/start`, "Start the sprint")) : null,
    s.status === "active" ? h("button", { "data-perm": "agents.run", onclick: async () => {
      try {
        const r = await api(`/sprints/${s.id}/run-agents`, { method: "POST" });
        again(h("div", { class: "banner" }, r.started.length ? `${T("Agents started on")}: ${r.started.map((x) => x.task).join(", ")}`
          : T("No task can go to an agent now"), r.skipped.length ? h("ul", {}, ...r.skipped.map((x) => h("li", {}, `${x.task}: ${T(x.reason)}`))) : null));
      } catch (err) { flash(msg, err.message, false); }
    } }, "Run agents on ready tasks") : null,
    s.status === "active" ? gate("sprints.manage", act(`/sprints/${s.id}/complete`, "Complete the sprint", "secondary")) : null);
  const columns = board.columns.filter((c) => c.tasks.length || ["ready", "in_progress", "code_review", "ready_for_testing", "testing", "human_review", "done"].includes(c.status));
  return h("div", { class: "card" }, head, h("p", {}, s.goal || ""),
    h("p", { class: "muted" }, `${s.done_points} / ${s.planned_points} ${T("points done")}` + (s.end_date ? ` · ${T("ends")} ${s.end_date.slice(0, 10)}` : "")),
    msg, h("p", { class: "muted small" }, T("Drag a card to another column to move it.")),
    h("div", { class: "board" }, ...columns.map((c) => {
      const col = h("div", { class: "column", "data-status": c.status },
        h("h4", {}, statusBadge(c.status), ` ${c.tasks.length}`), ...c.tasks.map((t) => {
          const card = taskCard(t, again);
          card.draggable = true;
          card.addEventListener("dragstart", (ev) => { draggedTask = t; ev.dataTransfer.setData("text/plain", t.key); ev.dataTransfer.effectAllowed = "move"; card.classList.add("dragging");
            document.querySelectorAll(".board .column").forEach((x) => x.classList.toggle("drop-ok", t.allowed.includes(x.dataset.status))); });
          card.addEventListener("dragend", () => { card.classList.remove("dragging"); document.querySelectorAll(".board .column").forEach((x) => x.classList.remove("drop-ok", "drop-over")); });
          return card;
        }));
      col.addEventListener("dragover", (ev) => { if (draggedTask) { ev.preventDefault(); col.classList.add("drop-over"); } });
      col.addEventListener("dragleave", () => col.classList.remove("drop-over"));
      col.addEventListener("drop", (ev) => { ev.preventDefault(); col.classList.remove("drop-over"); const t = draggedTask; draggedTask = null; if (t) moveByDrop(t, c.status, msg, again); });
      return col;
    })));
}

function taskCard(t, again) {
  const pick = h("select", { "aria-label": `Move ${t.key}` }, h("option", { value: "" }, "Move to…"),
    ...t.allowed.map((a) => h("option", { value: a }, NEXT_LABEL[a] || a)));
  const note = h("textarea", { placeholder: "Note", "aria-label": `Note for ${t.key}`, rows: 2, hidden: true });
  const assignee = h("input", { placeholder: "Assignee (agent or person)", "aria-label": `Assignee of ${t.key}`, hidden: true, value: t.assignee || "" });
  const passed = h("input", { type: "checkbox", style: "width:auto" });
  const passedRow = h("label", { class: "row", hidden: true }, passed, "Tests passed");
  const report = h("input", { placeholder: "Test report (optional)", "aria-label": `Test report of ${t.key}`, hidden: true });
  const msg = h("p", { class: "error small", role: "alert" });
  const go = h("button", { class: "small", hidden: true, onclick: async () => {
    const body = { to: pick.value, note: note.value };
    if (pick.value === "in_progress" && assignee.value.trim()) body.assignee = assignee.value.trim();
    if (pick.value === "done") body.evidence = { tests_passed: passed.checked, report: report.value || null };
    try { await api(`/projects/${state.project.id}/tasks/${t.key}/transition`, { method: "POST", body }); again(); }
    catch (err) {
      let text = err.message;
      try { const d = JSON.parse(text); text = d.problems ? d.problems.map(T).join(" · ") : d.message || text; } catch {}
      flash(msg, text, false);
    }
  } }, "Apply");
  pick.addEventListener("change", () => {
    const to = pick.value;
    note.hidden = !NOTE_MOVES.includes(to); assignee.hidden = to !== "in_progress";
    passedRow.hidden = report.hidden = to !== "done"; go.hidden = !to;
  });
  return h("div", { class: `task-card a-${t.type}` },
    h("div", { class: "row" }, h("strong", {}, t.key), h("span", { class: "chip" }, taskType(t.type)), h("span", { class: "muted" }, `${t.points} ${T("pts")}`)),
    h("div", {}, t.title), h("div", { class: "muted small" }, `${t.story} · ${t.story_title}`),
    t.assignee ? h("div", { class: "small" }, `${T("Assignee")}: ${t.assignee}`) : null,
    t.blocked_by.length ? h("div", { class: "small error" }, `${T("Waits for")}: ${t.blocked_by.join(", ")}`) : null,
    t.reason ? h("div", { class: "small muted" }, `“${t.reason}”`) : null,
    claudeCodeLine(t, again), agentForm(t, again), partForm(t, again), executionLine(t, again), qualityLine(t, again),
    t.decision ? decisionBox(t, again) : t.status === "done" ? reopenBox(t, again) : t.allowed.length ? h("div", { class: "move", "data-perm": "tasks.move" }, pick, assignee, note, passedRow, report, go) : null, msg,
    h("div", { class: "row" }, h("button", { class: "ghost small", onclick: () => showTaskDetails(t.key) }, "Details"),
      h("button", { class: "ghost small", onclick: () => showTaskEvents(t.key) }, "History"),
      h("button", { class: "ghost small", onclick: () => showText(`Task brief ${t.key}`, `/projects/${state.project.id}/tasks/${t.key}/brief`) }, "Brief"),
      h("button", { class: "ghost small", title: T("Do this task yourself with Claude Code, in the project folder"), onclick: () => showClaudePrompt(`/projects/${state.project.id}/tasks/${t.key}/claude-prompt`, `${T("Prompt for Claude Code")} · ${t.key}`) }, `🧑‍💻 ${T("Claude Code")}`)));
}

// A done task done again (e.g. in the project's new technology): back to the developer agent with your note.
function reopenBox(t, again) {
  const note = h("textarea", { rows: 2, dir: "auto", placeholder: T("What is to be done again, e.g. Rewrite it in Flutter (Dart) following the Technology"), "aria-label": `${T("Reopen")} ${t.key}` });
  const msg = h("p", { class: "small", role: "status" });
  const go = h("button", { class: "small", onclick: async () => {
    go.disabled = true;
    try { const r = await api(`/projects/${state.project.id}/tasks/${t.key}/decision`, { method: "POST", body: { action: "reopen", note: note.value } });
      flash(msg, r.resumed ? T("Reopened. The sprint run goes on.") : T("Reopened: run the sprint to do it again."), true); setTimeout(again, 800); }
    catch (err) {
      let text = err.message;
      try { const x = JSON.parse(text); text = x.problems ? x.problems.map(T).join(" · ") : x.message || x.detail || text; } catch {}
      flash(msg, text, false); go.disabled = false;
    }
  } }, `↺ ${T("Reopen")}`);
  return h("details", { class: "reopen", "data-perm": "tasks.move" }, h("summary", { class: "small muted" }, `↺ ${T("Reopen to do it again")}`),
    h("p", { class: "muted small" }, T("Back to the developer agent with your note, while its sprint is active. Once done again it goes into the next version.")), note, go, msg);
}

// A task in human review: an agent could not go on by itself and a person decides, so the sprint goes on.
function decisionBox(t, again) {
  const d = t.decision;
  const note = h("textarea", { rows: 3, dir: "auto", "aria-label": `${T("Your decision")} ${t.key}` });
  const latest = h("input", { type: "checkbox", style: "width:auto", checked: !d.committed && d.pending_files.length > 0 });
  const msg = h("p", { class: "small", role: "status" });
  const buttons = [];
  let chosen = null;
  const choices = {
    send_back: { label: `↩ ${T("Send back to the developer")}`, hint: T("Tell the developer agent what to do (your note is its instructions). The count of failed rounds starts again.") },
    accept: { label: `✔ ${T("Accept as done")}`, hint: T("The task is done as it is: its work is merged into the sprint branch and the tasks waiting for it can start. Say why you accept it.") },
    backlog: { label: T("Back to backlog"), hint: T("Take it out of the sprint for now (optional note).") },
    cancel: { label: T("Cancel task"), hint: T("Say why the task is cancelled.") },
  };
  const hint = h("p", { class: "muted small" });
  const latestRow = h("label", { class: "row small", hidden: true }, latest,
    `${T("Include the developer's latest attempt (not committed, its tests failed)")}: ${d.pending_files.slice(0, 6).join(", ")}${d.pending_files.length > 6 ? " …" : ""}`);
  const go = h("button", { class: "small", hidden: true, onclick: async () => {
    go.disabled = true;
    try {
      const r = await api(`/projects/${state.project.id}/tasks/${t.key}/decision`, { method: "POST",
        body: { action: chosen, note: note.value, include_latest: chosen === "accept" && latest.checked } });
      flash(msg, r.resumed ? T("Done. The sprint run goes on.") : T("Done."), true);
      setTimeout(again, 600);
    } catch (err) {
      let text = err.message;
      try { const x = JSON.parse(text); text = x.problems ? x.problems.map(T).join(" · ") : x.message || x.detail || text; } catch {}
      flash(msg, text, false); go.disabled = false;
    }
  } }, T("Apply"));
  const pick = (key) => {
    chosen = key;
    buttons.forEach((b) => b.classList.toggle("active", b.dataset.key === key));
    hint.textContent = choices[key].hint; go.hidden = false; go.textContent = choices[key].label;
    latestRow.hidden = !(key === "accept" && d.pending_files.length);
    note.placeholder = { send_back: T("e.g. Change plate_vs_canvas in the spec to 5.06; do not change the design"), accept: T("e.g. The design is right; the contrast still passes 3:1"), backlog: T("Note (optional)"), cancel: T("Why is it cancelled?") }[key];
    note.focus();
  };
  for (const [key, c] of Object.entries(choices)) {
    if (key === "accept" && !d.can_accept) continue;
    const b = h("button", { type: "button", class: `ghost small${key === "accept" ? " accept" : ""}`, "data-key": key, onclick: () => pick(key) }, c.label);
    buttons.push(b);
  }
  const committed = d.committed ? `${T("Work to merge")}: ${d.committed.slice(0, 8)}` : (d.pending_files.length ? T("No committed work yet, only the latest attempt") : T("No code produced yet: it can only be sent back, moved or cancelled"));
  return h("div", { class: "decision", "data-perm": "tasks.move" },
    h("div", { class: "row" }, h("strong", {}, `⚠ ${T("Needs your decision")}`), d.run_waiting ? h("span", { class: "chip" }, T("the sprint run waits for it")) : null),
    h("p", { class: "muted small" }, committed),
    h("div", { class: "row wrap" }, ...buttons), hint, latestRow, note, h("div", { class: "row" }, go), msg);
}

// Mark the card as being done in Claude Code: agents leave it; Claude Code's report moves it when it is finished.
function takeBox(path, data) {
  const m = path.match(/^\/projects\/([^/]+)\/tasks\/([^/]+)\/claude-prompt$/);
  if (!m) return null;
  const [, pid, key] = m;
  const trust = h("input", { type: "checkbox", style: "width:auto" });
  const msg = h("p", { class: "small", role: "status" });
  const take = h("button", { "data-perm": "tasks.move", onclick: async () => {
    take.disabled = true;
    try { await api(`/projects/${pid}/tasks/${key}/claude-code/take`, { method: "POST", body: { trust: trust.checked } });
      flash(msg, T("The card is In progress for Claude Code. When Claude Code writes its report, the card moves by itself."), true); }
    catch (err) { take.disabled = false; let t = err.message; try { t = JSON.parse(t).detail || t; } catch {} flash(msg, t, false); }
  } }, `🧑‍💻 ${T("I'm doing it in Claude Code")}`);
  return h("div", { class: "card take-box" },
    h("h3", {}, T("3. Let the card follow")),
    h("p", { class: "muted small" }, T("Mark the card as yours in Claude Code so no agent takes it. At the end Claude Code writes a report file (.agent/reports/T-n.json, explained in the prompt); the platform checks the commit on develop and moves the card: to code review by the platform's reviewers and Tester, or straight to done if you trust it.")),
    h("label", { class: "row small" }, trust, T("When it reports done with passing tests, mark the card done directly (no platform review)")),
    h("div", { class: "row" }, take), msg);
}

// The card of a task being done in Claude Code: its state, a problem with its report, work found without one.
function claudeCodeLine(t, again) {
  const c = t.claude_code;
  if (!c) return null;
  const pid = state.project.id;
  const msg = h("span", { class: "small", role: "status" });
  const label = { working: T("in progress in Claude Code"), in_review: T("reported done: in code review"), trusted: T("reported done: trusted"),
    blocked: T("reported blocked: in human review"), given_back: T("given back to the agents") }[c.status] || c.status;
  const post = (url, done) => async () => { try { await api(url, { method: "POST" }); done ? done() : again(); } catch (err) { let x = err.message; try { x = JSON.parse(x).detail || x; } catch {} flash(msg, x, false); } };
  return h("div", { class: "claude-line" },
    h("div", { class: "small" }, `🧑‍💻 ${label}`, c.by ? ` · ${c.by}` : "", c.trust ? ` · ${T("trusted")}` : "", c.commit ? [" · ", h("code", {}, c.commit.slice(0, 8))] : null),
    c.problem ? h("div", { class: "small error", dir: "auto" }, c.problem) : null,
    c.found ? h("div", { class: "small" }, `${T("Claude Code work found on develop")}: `, h("code", {}, c.found.commit.slice(0, 8)), ` ${c.found.subject} `,
      h("button", { class: "small", "data-perm": "tasks.move", onclick: post(`/projects/${pid}/tasks/${t.key}/claude-code/review-found`) }, T("Send to review"))) : null,
    c.status === "working" ? h("div", { class: "row", "data-perm": "tasks.move" },
      h("button", { class: "ghost small", onclick: post(`/projects/${pid}/claude-code/check`) }, T("Check now")),
      h("button", { class: "ghost small", onclick: post(`/projects/${pid}/tasks/${t.key}/claude-code/give-back`) }, T("Give back to the agents")), msg) : msg);
}

// A prompt to do a task (or a sprint) yourself with Claude Code in the real project, and the command that opens it.
async function showClaudePrompt(path, title) {
  let data;
  try { data = await api(path); } catch (err) { alert(err.message); return; }
  const msg = h("span", { class: "small", role: "status" });
  const copy = (text, what) => h("button", { class: "ghost small", onclick: async () => { try { await navigator.clipboard.writeText(text); flash(msg, `${T(what)} ${T("copied")}`, true); } catch { flash(msg, text, true); } } }, `⧉ ${T(what)}`);
  const save = h("button", { class: "ghost small", onclick: () => { const a = h("a", { href: URL.createObjectURL(new Blob([data.prompt], { type: "text/markdown" })), download: `${data.key}-claude-prompt.md` }); a.click(); } }, `↓ ${T("Download .md")}`);
  panel(title,
    h("p", { class: "muted" }, T("Open the real project in Claude Code on your computer and let it do the work, as you would in your IDE: it reads CLAUDE.md, the analysis and the code itself. It works on a branch work/T-n from develop and merges it into develop; the platform's agents and the next version take it from there. Then move the task to Done on the board.")),
    data.saved ? h("p", { class: "small" }, `${T("Saved in the project folder as")} `, h("code", {}, data.file)) : null,
    h("h3", {}, T("1. Once: let Git on your computer use the folder")), h("pre", { class: "console cmd" }, data.trust), copy(data.trust, "Command"),
    h("h3", {}, T("2. Open the project in Claude Code")), h("pre", { class: "console cmd" }, data.command), copy(data.command, "Command"),
    takeBox(path, data),
    h("h3", {}, T("The prompt")), h("div", { class: "row" }, copy(data.prompt, "Prompt"), save, msg),
    h("pre", { class: "prompt-text", dir: "auto" }, data.prompt));
}

async function showTaskEvents(key) {
  const events = await api(`/projects/${state.project.id}/tasks/${key}/events`);
  panel(`${T("Task history")} ${key}`, events.length ? h("table", {},
    h("thead", {}, h("tr", {}, ...["When", "From", "To", "By", "Note", "Evidence"].map((x) => h("th", {}, x)))),
    h("tbody", {}, ...events.map((e) => h("tr", {}, h("td", {}, new Date(e.at).toLocaleString()), h("td", {}, statusBadge(e.from)),
      h("td", {}, statusBadge(e.to)), h("td", {}, e.actor), h("td", {}, e.note || "–"),
      h("td", {}, Object.keys(e.evidence || {}).length ? JSON.stringify(e.evidence) : "–"))))) : h("p", { class: "muted" }, "No moves yet."));
}

// --- developer agents ---------------------------------------------------------------------------------
function executionLine(t, again) {
  const e = t.execution;
  const busy = e && ["queued", "running"].includes(e.status);
  const canRun = t.agent && ["ready", "in_progress", "bug_reported"].includes(t.status) && !busy && !t.blocked_by.length;
  const msg = h("span", { class: "error small", role: "alert" });
  return h("div", { class: "exec" },
    e ? h("button", { class: `ghost small exec-${e.status}`, onclick: () => showExecution(e.id) },
      busy ? `${T(AGENT_NAMES[e.agent_key])} ${T("is working…")}` : `${T(AGENT_NAMES[e.agent_key])}: ${T(e.status)}` +
        (e.tests_passed === true ? ` · ${T("tests passed")}` : e.tests_passed === false ? ` · ${T("tests failed")}` : "")) : null,
    canRun ? h("button", { class: "small", "data-perm": "agents.run", onclick: async () => {
      try { await api(`/projects/${state.project.id}/tasks/${t.key}/run-agent`, { method: "POST" }); again(); }
      catch (err) { flash(msg, err.message, false); }
    } }, `${T("Run")} ${T(AGENT_NAMES[t.agent])}`) : null,
    busy ? h("button", { class: "danger small", "data-perm": "agents.run", onclick: async () => {
      try { await api(`/executions/${e.id}/stop`, { method: "POST" }); again(); } catch (err) { flash(msg, err.message, false); }
    } }, T("Stop")) : null,
    e ? h("button", { class: "ghost small", onclick: () => showExecution(e.id) }, T("Logs and output")) : null, msg);
}

async function showExecution(id) {
  const e = await api(`/executions/${id}`);
  const rows = [["Agent", byBadge(e.produced_by) || T(AGENT_NAMES[e.agent_key])], ["Status", statusBadge(e.status)],
    ["Branch", h("code", {}, e.branch)], ["Commit", e.commit ? h("code", {}, e.commit.slice(0, 12)) : "–"],
    ["Runs in", e.backend === "docker" ? T("Docker sandbox (no network)") : T("API container (simulated agents only)")],
    ["Attempts", String(e.attempts)], ["Tests", e.tests_passed === null ? "–" : statusBadge(e.tests_passed ? "passed" : "failed")],
    ["Started by", e.started_by]];
  panel(`${T("Agent work on")} ${e.task}`,
    h("table", {}, h("tbody", {}, ...rows.map(([k, v]) => h("tr", {}, h("th", {}, k), h("td", {}, v))))),
    ["queued", "running"].includes(e.status) ? h("button", { class: "danger small", "data-perm": "agents.run", onclick: async () => {
      try { await api(`/executions/${e.id}/stop`, { method: "POST" }); showExecution(id); } catch (err) { alert(err.message); } } }, "Stop the agent") : null,
    e.summary ? h("div", {}, h("h3", {}, "Summary"), h("p", {}, e.summary)) : null,
    e.error ? h("p", { class: "error" }, e.error) : null,
    e.known_issues.length ? h("div", {}, h("h3", {}, "Known issues"), h("ul", {}, ...e.known_issues.map((x) => h("li", {}, x)))) : null,
    h("h3", {}, `${T("Changed files")} (${e.changed_files.length})`), h("ul", {}, ...e.changed_files.map((f) => h("li", {}, h("code", {}, f)))),
    e.workflow_run_id ? consoleView(e.workflow_run_id, ["queued", "running"].includes(e.status)) : null,
    h("h3", {}, "Commands"), h("table", {}, h("thead", {}, h("tr", {}, ...["Attempt", "Command", "Exit", "Time"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...e.command_log.map((c) => h("tr", {}, h("td", {}, String(c.attempt)), h("td", {}, h("code", {}, c.argv.join(" "))),
        h("td", {}, statusBadge(c.exit_code === 0 ? "passed" : `exit ${c.exit_code}`)), h("td", {}, `${c.duration_ms} ms`))))),
    h("details", {}, h("summary", {}, "Test output"), h("pre", {}, e.test_output || "–")),
    h("details", { open: true }, h("summary", {}, "Diff"), diffView(e.diff)),
    e.agent_runs.length ? h("div", { class: "row" }, ...e.agent_runs.map((r, i) =>
      h("button", { class: "ghost small", onclick: () => showAgentRun(r.agent_run_id) }, `${T("Agent input and output")} ${i + 1}`))) : null);
}

function diffView(text) {
  if (!text) return h("p", { class: "muted" }, "No changes.");
  const pre = h("pre", { class: "diff", dir: "ltr" });
  for (const line of text.split("\n")) {
    const cls = line.startsWith("+") && !line.startsWith("+++") ? "add" : line.startsWith("-") && !line.startsWith("---") ? "del"
      : line.startsWith("@@") ? "hunk" : line.startsWith("diff ") ? "file" : "";
    const span = document.createElement("span"); span.className = cls; span.textContent = line + "\n"; pre.append(span);
  }
  return pre;
}

// --- quality: reviews, the Tester, bugs ---------------------------------------------------------------
const REVIEWER_SHORT = { code_reviewer: "Code review", security_reviewer: "Security review", ux_reviewer: "UX review" };

function qualityLine(t, again) {
  const q = t.quality;
  const msg = h("span", { class: "error small", role: "alert" });
  const trigger = (path, label) => h("button", { class: "small secondary", "data-perm": "agents.run", onclick: async () => {
    try { await api(`/projects/${state.project.id}/tasks/${t.key}/${path}`, { method: "POST" }); again(); }
    catch (err) { flash(msg, err.message, false); }
  } }, label);
  const reviewing = Object.values(q.review).includes("running");
  const testing = q.test && ["queued", "running"].includes(q.test.status);
  const chips = [
    ...Object.entries(q.review).map(([k, v]) => h("span", { class: `chip q-${v}` }, `${T(REVIEWER_SHORT[k])}: ${T(v.replace(/_/g, " "))}`)),
    q.test ? h("span", { class: `chip q-${q.test.status}` }, `${T("Tests")}: ${T(q.test.status)}${q.test.retest ? ` (${T("retest")})` : ""}`) : null,
    ...q.bugs.map((b) => h("span", { class: "chip q-bug" }, b)),
    q.failed_rounds ? h("span", { class: "chip" }, `${T("Rework")} ${q.failed_rounds}/${q.max_failed_rounds}`) : null].filter(Boolean);
  if (!chips.length && !["code_review", "ready_for_testing"].includes(t.status)) return null;
  return h("div", { class: "exec" }, ...chips,
    t.status === "code_review" && !reviewing && t.execution?.commit ? trigger("review", T("Review")) : null,
    t.status === "ready_for_testing" && !testing ? trigger("test", T("Test")) : null,
    chips.length ? h("button", { class: "ghost small", onclick: () => showQuality(t.key) }, "Quality") : null, msg);
}

function findingsTable(findings) {
  if (!findings.length) return h("p", { class: "muted" }, "No findings.");
  return h("table", {}, h("thead", {}, h("tr", {}, ...["Severity", "Where", "Finding", "Suggestion"].map((x) => h("th", {}, x)))),
    h("tbody", {}, ...findings.map((f) => h("tr", {}, h("td", {}, h("span", { class: `sev sev-${f.severity}` }, T(f.severity))),
      h("td", {}, f.file ? h("code", {}, f.line ? `${f.file}:${f.line}` : f.file) : "–"), h("td", {}, f.message), h("td", {}, f.suggestion)))));
}

function bugView(b) {
  return h("div", { class: "story" }, h("div", { class: "row" }, h("a", { href: "#", onclick: (ev) => { ev.preventDefault(); showBug(b); } }, h("strong", {}, `${b.key} · ${b.title}`)),
    h("span", { class: `sev sev-${b.severity}` }, T(b.severity)), statusBadge(b.status)),
    h("p", {}, h("strong", {}, T("Steps")), ": ", b.steps.join(" → ")), h("p", {}, h("strong", {}, T("Expected")), ": ", b.expected),
    h("details", {}, h("summary", {}, "Actual"), h("pre", { dir: "ltr" }, b.actual)));
}

async function showQuality(key) {
  const q = await api(`/projects/${state.project.id}/tasks/${key}/quality`);
  const reviews = q.reviews.map((r) => h("div", { class: "story" },
    h("div", { class: "row" }, h("strong", { style: "flex:1" }, T(REVIEWER_SHORT[r.agent_key])), statusBadge(r.status), byBadge(r.produced_by)),
    r.summary ? h("p", {}, r.summary) : null, r.error ? h("p", { class: "error" }, r.error) : null, findingsTable(r.findings),
    r.agent_key === "ux_reviewer" && r.evidence ? uxEvidence(r) : null));
  const runs = q.test_runs.map((t) => h("div", { class: "story" },
    h("div", { class: "row" }, h("strong", { style: "flex:1" }, t.retest ? T("Retest with the same independent tests") : T("Independent tests")),
      statusBadge(t.status), byBadge(t.produced_by)),
    t.error ? h("p", { class: "error" }, t.error) : null,
    h("p", {}, ...t.files.map((f) => h("code", { class: "chip" }, f)), " ", h("code", {}, t.test_command.join(" "))),
    t.cases.length ? h("table", {}, h("thead", {}, h("tr", {}, ...["Test", "Checks", "Severity if it fails"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...t.cases.map((c) => h("tr", {}, h("td", {}, h("code", {}, c.name)), h("td", {}, c.expected || c.scenario),
        h("td", {}, h("span", { class: `sev sev-${c.severity}` }, T(c.severity))))))) : null,
    h("details", {}, h("summary", {}, "Test output"), h("pre", { dir: "ltr" }, t.output || "–"))));
  panel(`${T("Quality of")} ${key}`,
    h("p", { class: "muted" }, `${T("Failed review/test rounds")}: ${q.failed_rounds} / ${q.max_failed_rounds}`),
    h("h3", {}, "Bugs"), q.bugs.length ? h("div", {}, ...q.bugs.map(bugView)) : h("p", { class: "muted" }, "No bugs."),
    h("h3", {}, "Tests by the Tester"), runs.length ? h("div", {}, ...runs) : h("p", { class: "muted" }, "Not tested yet."),
    h("h3", {}, "Reviews"), reviews.length ? h("div", {}, ...reviews) : h("p", { class: "muted" }, "Not reviewed yet."));
}

function bugsCard(bugs) {
  const open = (b) => (ev) => { ev.preventDefault(); showBug(b); };
  return h("div", { class: "card" }, h("h3", {}, `${T("Bugs")} (${bugs.filter((b) => b.status === "open").length} ${T("open")})`),
    h("table", {}, h("thead", {}, h("tr", {}, ...["Bug", "Task", "Severity", "Status", "Title"].map((x) => h("th", {}, T(x))))),
      h("tbody", {}, ...bugs.map((b) => h("tr", { class: "bug-row" },
        h("td", {}, h("a", { href: "#", onclick: open(b), title: T("Open the bug") }, b.key)),
        h("td", {}, h("button", { class: "ghost small", onclick: () => showTaskDetails(b.task) }, b.task)),
        h("td", {}, h("span", { class: `sev sev-${b.severity}` }, T(b.severity))),
        h("td", {}, statusBadge(b.status)), h("td", { dir: "auto" }, h("a", { href: "#", onclick: open(b) }, b.title)))))));
}

// One bug: what was run, what was expected, what happened (the test output), and where to go next.
function showBug(b) {
  const failing = (b.actual || "").match(/Failing tests:\n([\s\S]*?)(?:\n\n|$)/);
  panel(`${b.key} · ${b.task}`,
    h("div", { class: "row" }, h("strong", { dir: "auto", style: "flex:1" }, b.title),
      h("span", { class: `sev sev-${b.severity}` }, T(b.severity)), statusBadge(b.status)),
    h("p", { class: "muted small" }, `${T("Reported")}: ${when(b.created_at)}`),
    h("h4", {}, T("Steps")), h("ol", {}, ...(b.steps || []).map((s) => h("li", { dir: "auto" }, s))),
    h("h4", {}, T("Expected")), h("p", { dir: "auto" }, b.expected || "–"),
    failing ? h("div", {}, h("h4", {}, T("Failing tests")), h("pre", { dir: "ltr", class: "small" }, failing[1].trim())) : null,
    h("h4", {}, T("Actual (test output)")), h("pre", { dir: "ltr", class: "bug-output" }, b.actual || "–"),
    h("div", { class: "row" },
      h("button", { class: "secondary", onclick: () => showTaskDetails(b.task) }, `${T("Open task")} ${b.task}`),
      h("button", { class: "ghost", onclick: () => showQuality(b.task) }, T("Reviews, tests and bugs of the task")),
      h("button", { class: "ghost", onclick: async () => { try { await navigator.clipboard.writeText(
        `${b.key} (${b.task}) ${b.title}\n${T("Expected")}: ${b.expected}\n\n${b.actual}`); } catch { /* ignore */ } } }, T("Copy"))));
}

// --- releases ------------------------------------------------------------------------------------------
async function releasesCard(releasable, rels, again) {
  const msg = h("p", { class: "error", role: "alert" });
  const credentials = await api("/credentials").catch(() => []);
  const github = credentials.filter((c) => c.host === "github.com");
  const sprintSel = h("select", { "aria-label": "Sprint to release" }, ...releasable.map((x) => h("option", { value: x.id }, `${sprintTitle(x)} · ${x.done_points} ${T("points done")}`)));
  const target = h("select", { "aria-label": "Release target" }, h("option", { value: "simulation" }, "Simulation (local, nothing leaves this machine)"),
    h("option", { value: "github" }, "GitHub pull request"));
  const repo = h("input", { placeholder: "https://github.com/owner/repository", "aria-label": "GitHub repository", value: state.project.repository_url || "" });
  const cred = h("select", { "aria-label": "GitHub credential" }, ...github.map((c) => h("option", { value: c.id }, `${c.name} (…${c.token_hint})`)));
  const base = h("input", { placeholder: "Base branch (default: the repository's)", "aria-label": "Base branch" });
  const issues = h("input", { type: "checkbox", style: "width:auto" });
  const ghFields = h("div", { class: "grid-2col", hidden: true }, h("label", {}, "Repository", repo),
    h("label", {}, "Credential", github.length ? cred : h("span", { class: "muted" }, "Add a GitHub token under credentials first")),
    h("label", {}, "Base branch", base), h("label", { class: "row" }, issues, "Create one issue per story"));
  target.addEventListener("change", () => { ghFields.hidden = target.value !== "github"; });
  const form = releasable.length ? h("div", { "data-perm": "releases.manage" },
    h("p", { class: "muted" }, "The DevOps Engineer adds the container and CI, every task's tests run on the sprint branch and the change is scanned for secrets. You approve the release (push and pull request), then the merge once the checks are green."),
    h("div", { class: "row" }, h("label", {}, "Sprint", sprintSel), h("label", {}, "Target", target)), ghFields, msg,
    h("button", { onclick: async () => {
      const body = { target: target.value };
      if (target.value === "github") Object.assign(body, { repository_url: repo.value || null, credential_id: cred.value || null,
        base_branch: base.value || null, create_issues: issues.checked });
      try { await api(`/sprints/${sprintSel.value}/release`, { method: "POST", body }); again(); } catch (err) { flash(msg, err.message, false); }
    } }, "Prepare release")) : null;
  return h("div", { class: "card" }, h("h2", {}, "Releases"), form, ...rels.map((r) => releaseView(r, again)));
}

const RELEASE_STEPS = ["preparing", "awaiting_approval", "publishing", "checks_pending", "awaiting_merge", "merging", "merged"];

function releaseView(r, again) {
  const msg = h("p", { class: "error", role: "alert" });
  const decide = (decision) => async () => {
    try { await api(`/approvals/${r.pending_approval.id}/decision`, { method: "POST", body: { decision } }); refreshApprovalCount(); again(); }
    catch (err) { flash(msg, err.message, false); }
  };
  const step = RELEASE_STEPS.indexOf(r.status);
  return h("div", { class: "story" },
    h("div", { class: "row" }, h("strong", { style: "flex:1" }, `${r.sprint} → ${r.mode === "github" ? r.repository : T("simulated remote")}`),
      statusBadge(r.status), byBadge(r.produced_by)),
    h("ol", { class: "steps" }, ...RELEASE_STEPS.map((x, i) => h("li", { class: i < step ? "done" : i === step ? "current" : "" }, T(x.replace(/_/g, " "))))),
    r.error ? h("p", { class: "error" }, r.error) : null,
    h("p", { class: "muted" }, `${T("Tasks")}: ${r.tasks.join(", ")} · ${T("Branch")}: `, h("code", {}, r.head_branch),
      r.base_branch ? [" → ", h("code", {}, r.base_branch)] : null),
    r.pr_url ? h("p", {}, T("Pull request") + ": ", r.pr_url.startsWith("https://")
      ? h("a", { href: r.pr_url, target: "_blank", rel: "noopener noreferrer" }, r.pr_url) : h("code", {}, r.pr_url)) : null,
    r.issues.length ? h("p", {}, T("Issues") + ": ", ...r.issues.map((i) => h("a", { href: i.url, target: "_blank", rel: "noopener noreferrer", class: "chip" }, `#${i.number}`))) : null,
    r.devops.summary ? h("p", {}, h("strong", {}, T("DevOps Engineer")), ": ", r.devops.summary, " ", ...r.devops.files.map((f) => h("code", { class: "chip" }, f))) : null,
    r.local_checks.length ? h("details", { open: r.status === "checks_failed" }, h("summary", {}, "Checks before release"),
      h("table", {}, h("tbody", {}, ...r.local_checks.map((c) => h("tr", {}, h("td", {}, h("code", {}, c.argv.join(" "))),
        h("td", {}, statusBadge(c.exit_code === 0 ? "passed" : "failed")), h("td", {}, h("details", {}, h("summary", {}, "Output"), h("pre", { dir: "ltr" }, c.output)))))))) : null,
    r.secret_findings.length ? h("p", { class: "error" }, `${T("Possible secrets")}: ${r.secret_findings.join("; ")}`) : null,
    r.ci_checks.length ? h("div", {}, h("h4", {}, "CI checks"), h("ul", {}, ...r.ci_checks.map((c) => h("li", {},
      c.url ? h("a", { href: c.url, target: "_blank", rel: "noopener noreferrer" }, c.name) : c.name, " ",
      statusBadge(c.status === "completed" ? (c.conclusion === "success" ? "passed" : c.conclusion) : c.status))))) : null,
    r.notes_md ? h("details", {}, h("summary", {}, "Release notes"), h("pre", {}, r.notes_md)) : null, msg,
    h("div", { class: "row" },
      r.pending_approval ? [h("strong", {}, r.pending_approval.type === "RELEASE" ? T("Approve the push and pull request?") : T("Checks are green. Approve the merge?")),
        h("button", { "data-perm": "releases.approve", onclick: decide("approve") }, r.pending_approval.type === "RELEASE" ? "Approve release" : "Approve merge"),
        h("button", { class: "danger", "data-perm": "releases.approve", onclick: decide("reject") }, "Reject")] : null,
      ["checks_pending", "ci_failed"].includes(r.status) ? h("button", { class: "secondary", "data-perm": "releases.manage", onclick: async () => {
        try { await api(`/releases/${r.id}/refresh-checks`, { method: "POST" }); again(); } catch (err) { flash(msg, err.message, false); }
      } }, "Refresh checks") : null));
}

// --- UX: evidence of the UX review, requirement changes and their impact -----------------------------------
function uxEvidence(r) {
  const e = r.evidence, report = e.report || { violations: [], checked: [], not_checked: [] };
  const shots = h("div", { class: "gallery" });
  for (const shot of e.screenshots || []) {
    const img = h("img", { alt: `${shot.page} (${shot.viewport})`, class: "shot" });
    api(`/ux-reviews/${r.id}/screenshots/${encodeURIComponent(shot.name)}`, { raw: true })
      .then(async (res) => { img.src = URL.createObjectURL(await res.blob()); });
    shots.append(h("figure", {}, img, h("figcaption", {}, `${shot.page} · ${T(shot.viewport)}`)));
  }
  return h("details", {}, h("summary", {}, `${T("Automated accessibility and spec check")}: ${report.violations.length} ${T("violations")}`),
    h("p", { class: "muted" }, `${T("Checked")}: ${report.checked.join(", ") || "–"}` +
      (report.not_checked.length ? ` · ${T("Not checked automatically")}: ${report.not_checked.join(", ")}` : "")),
    report.violations.length ? h("table", {}, h("thead", {}, h("tr", {}, ...["Severity", "WCAG", "Where", "Finding"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...report.violations.map((v) => h("tr", {}, h("td", {}, h("span", { class: `sev sev-${v.severity}` }, T(v.severity))),
        h("td", {}, v.wcag), h("td", {}, h("code", {}, `${v.file}:${v.line}`)), h("td", {}, v.message))))) : null,
    h("h4", {}, "Screenshots"), (e.screenshots || []).length ? shots : h("p", { class: "muted" }, e.screenshot_note || "None"));
}

function requirementEditor(r, root) {
  const msg = h("p", { class: "error", role: "alert" });
  const title = h("input", { value: r.title, "aria-label": "Title" });
  const description = h("textarea", { "aria-label": "Description", rows: 5 }, r.description || "");
  const priority = h("select", { "aria-label": "Priority" }, ...["low", "medium", "high", "critical"].map((p) => h("option", { value: p, selected: p === r.priority }, p)));
  return h("details", { class: "card", "data-perm": "requirements.edit" }, h("summary", {}, "Edit requirement"),
    h("p", { class: "muted" }, "If the requirement was already analysed and approved, the change is recorded with its UX impact: the stories whose UX must be reviewed, related stories in other requirements, and the screens to revisit."),
    h("label", {}, "Title", title), h("label", {}, "Description", description), h("label", {}, "Priority", priority), msg,
    h("button", { onclick: async () => {
      try {
        const res = await api(`/projects/${state.project.id}/requirements/${r.key}`, { method: "PATCH",
          body: { title: title.value, description: description.value, priority: priority.value } });
        state.requirement = { ...r, ...res.requirement }; renderRequirement(root);
      } catch (err) { flash(msg, err.message, false); }
    } }, "Save changes"));
}

async function requirementChanges(r, root) {
  const changes = await api(`/projects/${state.project.id}/requirements/${r.key}/changes`);
  if (!changes.length) return [];
  const current = changes[0];
  if (current.status === "reanalyzing") poll(() => renderRequirement(root), 1200);
  const older = changes.slice(1);
  return [changeCard(current, root), older.length ? h("details", { class: "card" }, h("summary", {}, `${T("Earlier changes")} (${older.length})`),
    h("ul", {}, ...older.map((c) => h("li", {}, `${new Date(c.created_at).toLocaleString()} · `, statusBadge(c.status), ` · ${c.after.title}`)))) : null].filter(Boolean);
}

function changeCard(c, root) {
  const msg = h("p", { class: "error", role: "alert" });
  const imp = c.impact;
  const storyList = (items) => h("ul", {}, ...items.map((s) => h("li", {}, h("strong", {}, `${s.key} `), s.title,
    h("span", { class: "muted" }, ` (${s.requirement}) — ${T(s.why)}`), s.ux_status === "needs_review" ? [" ", h("span", { class: "chip q-running" }, T("UX needs review"))] : null)));
  const chooser = modelChooser(["ux_designer"]);
  const act = (path, label, body, cls) => h("button", { class: cls, onclick: async () => {
    try { await api(path, { method: "POST", body }); renderRequirement(root); } catch (err) { flash(msg, err.message, false); }
  } }, label);
  const proposal = c.proposal && c.proposal.story_specs ? h("div", {}, h("h3", {}, "Proposed UX revision"),
    h("p", {}, c.proposal.summary),
    ...c.proposal.story_specs.map((spec) => {
      const before = (c.proposal.current || []).find((x) => x.story_ref === spec.story_ref) || {};
      const rows = [["User flow", (before.user_flow || []).join(" → "), spec.user_flow.join(" → ")],
        ["Microcopy", (before.microcopy || []).map((m) => `${m.element}: “${m.text}”`).join(" · "), spec.microcopy.map((m) => `${m.element}: “${m.text}”`).join(" · ")],
        ["UX acceptance criteria", (before.ux_acceptance_criteria || []).join(" · "), spec.ux_acceptance_criteria.join(" · ")]];
      return h("div", { class: "story" }, h("strong", {}, spec.story_ref), h("table", {},
        h("thead", {}, h("tr", {}, ...["", "Now", "Proposed"].map((x) => h("th", {}, x)))),
        h("tbody", {}, ...rows.map(([k, a, b]) => h("tr", {}, h("th", {}, k), h("td", {}, a || "–"), h("td", { class: a !== b ? "changed" : "" }, b || "–"))))));
    })) : null;
  return h("div", { class: "card" },
    h("div", { class: "row" }, h("h3", { style: "flex:1" }, "Requirement change and UX impact"), statusBadge(c.status), byBadge(c.produced_by)),
    h("details", {}, h("summary", {}, "What changed"), h("table", {}, h("tbody", {},
      h("tr", {}, h("th", {}, "Before"), h("td", {}, h("strong", {}, c.before.title), h("p", {}, c.before.description))),
      h("tr", {}, h("th", {}, "After"), h("td", {}, h("strong", {}, c.after.title), h("p", {}, c.after.description)))))),
    h("h4", {}, "Stories of this requirement"), imp.direct.length ? storyList(imp.direct) : h("p", { class: "muted" }, "None."),
    h("h4", {}, "Related stories in other requirements"), imp.related.length ? storyList(imp.related) : h("p", { class: "muted" }, "None."),
    imp.concepts.length ? h("p", {}, `${T("Shared concepts")}: `, ...imp.concepts.map((x) => h("span", { class: "chip" }, x))) : null,
    h("h4", {}, "Screens (frontend and UX tasks) to revisit"), imp.tasks.length ? h("ul", {}, ...imp.tasks.map((t) =>
      h("li", {}, h("strong", {}, `${t.key} `), t.title, " ", statusBadge(t.status), h("span", { class: "muted" }, ` — ${T(t.action)}`)))) : h("p", { class: "muted" }, "None."),
    c.error ? h("p", { class: "error" }, c.error) : null, msg,
    ["open", "failed"].includes(c.status) ? h("div", { "data-perm": "agents.run" }, chooser.element, h("div", { class: "row" },
      h("button", { onclick: async () => {
        try { await api(`/requirement-changes/${c.id}/reanalyze-ux`, { method: "POST", body: { models: chooser.read() } }); renderRequirement(root); }
        catch (err) { flash(msg, err.message, false); }
      } }, "Re-analyse the UX"), act(`/requirement-changes/${c.id}/dismiss`, "No UX impact", undefined, "ghost"))) : null,
    c.status === "reanalyzing" ? h("p", { class: "muted" }, "The UX Designer is revising the affected stories…") : null,
    proposal, c.approval_id ? renderDecision({ approval_id: c.approval_id }, null, { onDone: () => renderRequirement(root) }) : null,
    c.status === "applied" ? h("p", { class: "ok" }, `${T("Applied to")}: ${c.applied.stories.join(", ")}` +
      (c.applied.tasks_to_revisit.length ? ` · ${T("Revisit")}: ${c.applied.tasks_to_revisit.map((t) => t.key).join(", ")}` : "")) : null);
}

// --- Phase 8: dashboard views ---------------------------------------------------------------------------
const VIEWS = { dashboard: renderDashboard, approvals: renderApprovals, activity: renderActivity, usage: renderUsage,
                import: renderImport, backups: renderBackups, settings: renderSettings, users: renderUsers, roles: renderRoles, account: renderAccount };
document.querySelectorAll("[data-view]").forEach((b) => b.addEventListener("click", () => openView(b.dataset.view)));

function openView(name, params = new URLSearchParams()) {
  clearTimers(); state.project = null; state.requirement = null; state.access = null; state.currentView = name; state.projectTab = undefined;
  const keep = { approvals: ["status"], usage: ["days", "project"], users: ["user"] }[name] || [];
  setRoute(name, Object.fromEntries(keep.filter((k) => params.get(k)).map((k) => [k, params.get(k)])));
  document.querySelectorAll("#project-list button").forEach((b) => b.setAttribute("aria-current", "false"));
  document.querySelectorAll("[data-view]").forEach((b) => (b.dataset.view === name ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current")));
  const view = $("#project-view");
  view.replaceChildren(h("p", { class: "muted" }, "Loading…"));
  const args = { approvals: [params.get("status") || undefined], usage: [params.get("days") ? Number(params.get("days")) : undefined, params.get("project") || undefined] }[name] || [];
  VIEWS[name](view, ...args).then(() => { if (name === "users" && params.get("user")) showUser(params.get("user"), view); })
    .catch((err) => view.replaceChildren(h("p", { class: "error" }, err.message)));
}

async function refreshApprovalCount() {
  try {
    const pending = (await api("/approvals")).filter((a) => a.can_decide);  // only what you can decide
    const badge = $("#approval-count"); badge.hidden = !pending.length; badge.textContent = String(pending.length);
  } catch {}
}

const when = (iso) => (iso ? new Date(iso).toLocaleString(state.lang === "ar" ? "ar" : undefined) : "–");
const num = (n) => Number(n || 0).toLocaleString(state.lang === "ar" ? "ar" : undefined);
const stat = (label, value, cls = "") => h("div", { class: `stat ${cls}` }, h("div", { class: "stat-value" }, String(value)), h("div", { class: "stat-label" }, label));
const progress = (done, total) => h("div", { class: "bar", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(total || 0), "aria-valuenow": String(done || 0) },
  h("span", { style: `width:${total ? Math.round((100 * done) / total) : 0}%` }));

async function renderDashboard(view) {
  const v = state.view;
  const data = await api("/dashboard");
  if (v !== state.view) return;
  const projects = await api("/projects");
  const byId = Object.fromEntries(projects.map((p) => [p.id, p]));
  const cards = data.projects.map((p) => h("button", { class: "card project-card", onclick: () => openProject(byId[p.id]) },
    h("div", { class: "row" }, h("strong", { style: "flex:1" }, p.name), p.pending_approvals ? h("span", { class: "chip q-running" }, `${p.pending_approvals} ${T("waiting for you")}`) : null),
    h("div", { class: "muted small" }, `${T("Idea")}: ${T(p.inception_status.replace(/_/g, " "))} · ${T("Requirements")}: ${Object.values(p.requirements).reduce((a, b) => a + b, 0)}`),
    p.active_sprint ? h("div", {}, h("div", { class: "small" }, `${p.active_sprint.key} · ${p.active_sprint.done_points}/${p.active_sprint.planned_points} ${T("points done")}`),
      progress(p.active_sprint.done_points, p.active_sprint.planned_points)) : h("div", { class: "muted small" }, "No active sprint"),
    h("div", { class: "row small" }, h("span", {}, `${T("Open tasks")}: ${p.open_tasks}`), h("span", {}, `${T("Done")}: ${p.done_tasks}`),
      p.needs_human ? h("span", { class: "error" }, `${T("Needs a person")}: ${p.needs_human}`) : null,
      p.open_bugs ? h("span", { class: "error" }, `${T("Open bugs")}: ${p.open_bugs}`) : null),
    h("div", { class: "muted small" }, `${T("Last activity")}: ${when(p.last_activity)}`)));
  view.replaceChildren(h("h1", {}, "Dashboard"),
    h("div", { class: "stats" }, stat(T("Approvals waiting"), data.pending_approvals, data.pending_approvals ? "warn" : ""),
      stat(T("Agents working now"), data.agents_running), stat(T("Tasks needing a person"), data.needs_human, data.needs_human ? "bad" : ""),
      stat(T("Agent runs, last 7 days"), num(data.last_7_days.agent_runs)),
      stat(T("Tokens, last 7 days"), num(data.last_7_days.input_tokens + data.last_7_days.output_tokens))),
    data.simulation ? h("p", { class: "banner" }, "Simulation mode: agents are simulated, no model is called") : null,
    cards.length ? h("div", { class: "project-grid" }, ...cards) : h("p", { class: "muted" }, "Choose or create a project."));
  if (data.agents_running) poll(() => renderDashboard(view), 4000);
}

const APPROVAL_LABEL = { PROJECT_INCEPTION: "Project idea", REQUIREMENT_ANALYSIS: "Requirement analysis", SPRINT_PLAN: "Sprint plan", DELIVERY_PLAN: "Delivery plan",
  RELEASE: "Release (push and pull request)", MERGE: "Merge the pull request", UX_UPDATE: "UX revision" };
const NO_CHANGES = new Set(["RELEASE", "MERGE"]);

async function renderApprovals(view, status = "pending") {
  setParams({ status: status === "pending" ? null : status });
  const v = state.view;
  const [items, projects] = await Promise.all([api(`/approvals?status=${status}`), api("/projects")]);
  if (v !== state.view) return;
  refreshApprovalCount();
  const byId = Object.fromEntries(projects.map((p) => [p.id, p]));
  const tabs = h("div", { class: "tabs", role: "tablist" }, ...["pending", "approved", "rejected", "changes_requested"].map((s) =>
    h("button", { role: "tab", "aria-selected": String(s === status), onclick: () => renderApprovals(view, s) }, T(s.replace(/_/g, " ")))));
  const row = (a) => {
    const comment = h("input", { placeholder: "Comment", "aria-label": `Comment on ${a.type}` });
    const msg = h("span", { class: "error small", role: "alert" });
    const decide = (decision) => h("button", { class: decision === "approve" ? "small" : decision === "reject" ? "small danger" : "small secondary",
      onclick: async () => {
        try { await api(`/approvals/${a.id}/decision`, { method: "POST", body: { decision, comment: comment.value || null } });
          refreshApprovalCount(); renderApprovals(view, status); } catch (err) { flash(msg, err.message, false); }
      } }, { approve: "Approve", reject: "Reject", request_changes: "Request changes" }[decision]);
    return h("div", { class: "story" },
      h("div", { class: "row" }, h("strong", { style: "flex:1" }, `${T(APPROVAL_LABEL[a.type] || a.type)} · ${a.summary}`), statusBadge(a.status)),
      h("div", { class: "muted small" }, `${a.project} · ${T("requested by")} ${T(AGENT_NAMES[a.requested_by] || a.requested_by)} · ${when(a.created_at)}`
        + (a.decided_by ? ` · ${T("decided by")} ${a.decided_by} ${when(a.decided_at)}` : "")),
      a.decision ? h("p", {}, `“${a.decision}”`) : null,
      h("div", { class: "row" }, h("button", { class: "ghost small", onclick: () => byId[a.project_id] && openProject(byId[a.project_id], a.place) }, "Open to review"),
        a.status === "pending" && a.can_decide ? [comment, decide("approve"), NO_CHANGES.has(a.type) ? null : decide("request_changes"), decide("reject")] : null,
        a.status === "pending" && !a.can_decide ? h("span", { class: "muted small" }, "Your role on this project cannot decide this approval") : null, msg));
  };
  view.replaceChildren(h("h1", {}, "Approvals"),
    h("p", { class: "muted" }, "Everything the agents are waiting for, across all projects. Open an item to see the full analysis, plan or release before deciding."),
    tabs, items.length ? h("div", {}, ...items.map(row)) : h("p", { class: "muted" }, "Nothing here."));
}

const ACTION_LABEL = { "agent.started": "started", "agent.succeeded": "finished", "agent.failed": "failed", "task.moved": "moved a task",
  "task.agent_started": "gave a task to an agent", "requirement.created": "added a requirement", "requirement.changed": "changed a requirement",
  "bug.opened": "opened a bug", "release.merged": "merged a release", "release.pull_request": "opened a pull request",
  "sprint.started": "started a sprint", "sprint.completed": "completed a sprint", "task.review_started": "started a review" };

function activityRow(e) {
  const d = e.detail || {};
  const note = d.note && d.note.length > 160 ? d.note.slice(0, 160) + "…" : d.note;
  const bits = [d.key, d.status ? T(String(d.status).replace(/_/g, " ")) : null, d.task, d.sprint, d.severity,
    d.model ? modelText(d.model, d.provider === "simulation" ? " (simulated)" : "") : null, d.tokens ? `${num(d.tokens)} ${T("tokens")}` : null, note].filter(Boolean);
  return h("li", { class: `activity ${e.kind} ${e.action.replace(/\./g, "-")}` },
    h("time", { datetime: e.at }, new Date(e.at).toLocaleTimeString(state.lang === "ar" ? "ar" : undefined)),
    h("span", { class: "chip" }, e.project || "–"),
    h("span", {}, h("strong", {}, T(AGENT_NAMES[e.actor] || e.actor)), " ", T(ACTION_LABEL[e.action] || e.action.replace(/[._]/g, " ")), ...bits.flatMap((b) => [" · ", b])),
    d.agent_run_id ? h("button", { class: "ghost small", onclick: () => showAgentRun(d.agent_run_id) }, "Input and output") : null);
}

async function renderActivity(view) {
  const v = state.view;
  const projects = await api("/projects");
  const filter = h("select", { "aria-label": "Project" }, h("option", { value: "" }, "All projects"), ...projects.map((p) => h("option", { value: p.id }, p.name)));
  const live = h("span", { class: "chip", role: "status" }, "Connecting…");
  const list = h("ul", { class: "feed", "aria-live": "polite" });
  const load = async () => {
    state.stream?.abort();
    const q = filter.value ? `?project_id=${filter.value}` : "";
    const recent = await api(`/activity${q}`);
    if (v !== state.view) return;
    list.replaceChildren(...recent.map(activityRow));
    stream(q);
  };
  const stream = async (q) => {
    const controller = new AbortController(); state.stream = controller;
    while (!controller.signal.aborted && v === state.view) {
      try {
        const res = await fetch(`${API}/events/stream${q}${q ? "&" : "?"}timeout=300`, { headers: { Authorization: `Bearer ${state.token}` }, signal: controller.signal });
        if (res.status === 401) return logout();
        live.textContent = T("Live"); live.className = "chip q-approved";
        const reader = res.body.getReader(); const decoder = new TextDecoder(); let buffer = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let i;
          while ((i = buffer.indexOf("\n\n")) >= 0) {
            const chunk = buffer.slice(0, i); buffer = buffer.slice(i + 2);
            const data = chunk.split("\n").find((l) => l.startsWith("data: "));
            if (chunk.includes("event: activity") && data) {
              const event = JSON.parse(data.slice(6));
              list.prepend(activityRow(event));
              if (event.action === "agent.started" || event.action.startsWith("release") || event.action.includes("approval")) refreshApprovalCount();
            }
          }
        }
      } catch (err) { if (controller.signal.aborted) return; }
      live.textContent = T("Reconnecting…"); live.className = "chip q-running";
      await new Promise((r) => setTimeout(r, 2000));
    }
  };
  filter.addEventListener("change", load);
  view.replaceChildren(h("div", { class: "row" }, h("h1", { style: "flex:1" }, "Activity"), live, filter),
    h("p", { class: "muted" }, "What people and agents do, as it happens: actions, agent runs with their model and tokens."), list);
  await load();
}

async function renderUsage(view, days = 30, projectId = "") {
  setParams({ days: days === 30 ? null : days, project: projectId || null });
  const v = state.view;
  const [data, projects] = await Promise.all([api(`/usage?days=${days}${projectId ? `&project_id=${projectId}` : ""}`), api("/projects")]);
  if (v !== state.view) return;
  const daySel = h("select", { "aria-label": "Period" }, ...[7, 30, 90, 365].map((d) => h("option", { value: d, selected: d === days }, `${d} ${T("days")}`)));
  const projSel = h("select", { "aria-label": "Project" }, h("option", { value: "" }, "All projects"), ...projects.map((p) => h("option", { value: p.id, selected: p.id === projectId }, p.name)));
  const reload = () => renderUsage(view, Number(daySel.value), projSel.value);
  daySel.addEventListener("change", reload); projSel.addEventListener("change", reload);
  const money = (x) => (data.prices_configured ? `$${x.toFixed(2)}` : "–");
  const table = (title, rows) => h("div", { class: "card" }, h("h3", {}, title), rows.length ? h("table", {},
    h("thead", {}, h("tr", {}, ...["", "Runs", "Failed", "Input tokens", "Output tokens", "Average time", "Cost"].map((x) => h("th", {}, x)))),
    h("tbody", {}, ...rows.map((r) => h("tr", {}, h("td", {}, T(r.name)), h("td", {}, num(r.runs)), h("td", {}, r.failed ? h("span", { class: "error" }, num(r.failed)) : "0"),
      h("td", {}, num(r.input_tokens)), h("td", {}, num(r.output_tokens)), h("td", {}, duration(r.avg_duration_ms / 1000)), h("td", {}, money(r.cost))))))
    : h("p", { class: "muted" }, "No agent runs in this period."));
  const peak = Math.max(1, ...data.by_day.map((d) => d.input_tokens + d.output_tokens));
  const chart = h("div", { class: "card" }, h("h3", {}, "Tokens per day"), h("div", { class: "chart", role: "img", "aria-label": T("Tokens per day") },
    ...data.by_day.map((d) => h("div", { class: "col", title: `${d.name}: ${num(d.input_tokens + d.output_tokens)}` },
      h("span", { style: `height:${Math.round((100 * (d.input_tokens + d.output_tokens)) / peak)}%` }), h("small", {}, d.name.slice(5))))));
  const t = data.total;
  view.replaceChildren(h("div", { class: "row" }, h("h1", { style: "flex:1" }, "Usage and cost"), daySel, projSel),
    h("div", { class: "stats" }, stat(T("Agent runs"), num(t.runs)), stat(T("Failed"), num(t.failed), t.failed ? "bad" : ""),
      stat(T("Input tokens"), num(t.input_tokens)), stat(T("Output tokens"), num(t.output_tokens)), stat(T("Cost"), money(t.cost))),
    t.simulated ? h("p", { class: "banner" }, `${num(t.simulated)} ${T("simulated runs: their tokens are estimates and they cost nothing.")}`) : null,
    data.prices_configured ? null : h("p", { class: "muted" }, "Cost is shown when model prices are set in MODEL_PRICES (USD per million input and output tokens)."),
    chart, table(T("By agent"), data.by_agent), table(T("By model"), data.by_model), table(T("By kind of work"), data.by_work),
    projectId ? null : table(T("By project"), data.by_project));
}

async function renderImport(view) {
  const credentials = await api("/credentials").catch(() => []);
  const msg = h("p", { class: "error", role: "alert" });
  const status = h("div", { role: "status" });
  const mode = h("select", { "aria-label": "Source" }, h("option", { value: "git" }, "Git repository"), h("option", { value: "zip" }, "ZIP archive"));
  const name = h("input", { placeholder: "Project name (optional for Git)", "aria-label": "Project name" });
  const url = h("input", { placeholder: "https://github.com/owner/repository", "aria-label": "Repository URL" });
  const branch = h("input", { placeholder: "Branch (default branch if empty)", "aria-label": "Branch" });
  const cred = h("select", { "aria-label": "Credential" }, h("option", { value: "" }, "Public repository (no credential)"),
    ...credentials.map((c) => h("option", { value: c.id }, `${c.name} · ${c.host} (…${c.token_hint})`)));
  const file = h("input", { type: "file", accept: ".zip,application/zip", "aria-label": "ZIP archive" });
  const git = h("div", {}, h("label", {}, "Repository URL", url), h("label", {}, "Branch", branch), h("label", {}, "Credential", cred));
  const zip = h("div", { hidden: true }, h("label", {}, "ZIP archive", file));
  mode.addEventListener("change", () => { git.hidden = mode.value !== "git"; zip.hidden = mode.value !== "zip"; });
  const watch = async (project) => {
    const s = await api(`/projects/${project.id}/import-status`);
    status.replaceChildren(h("p", {}, `${T(s.import_stage || s.import_status)} · ${s.import_progress}%`), progress(s.import_progress, 100),
      s.import_error ? h("p", { class: "error" }, s.import_error) : null,
      s.excluded_secret_files.length ? h("p", { class: "muted small" }, `${T("Secret files left out")}: ${s.excluded_secret_files.join(", ")}`) : null);
    if (["queued", "importing"].includes(s.import_status)) return poll(() => watch(project), 1000);
    if (s.import_status === "ready") await loadProjects(project.id);
  };
  view.replaceChildren(h("h1", {}, "Import a project"),
    h("div", { class: "card stack" }, h("p", { class: "muted" }, "Bring existing code: agents analyse new requirements with its context, and develop on top of it in their own branches. Secret files (.env, keys) are left out; the code is never run outside the Docker sandbox."),
      h("label", {}, "Source", mode), h("label", {}, "Name", name), git, zip, msg,
      h("button", { onclick: async () => {
        try {
          let project;
          if (mode.value === "git") {
            project = await api("/projects/import/repository", { method: "POST", body: { repository_url: url.value,
              branch: branch.value || null, credential_id: cred.value || null, name: name.value || null } });
          } else {
            if (!file.files.length) return flash(msg, T("Choose a ZIP archive"), false);
            const form = new FormData(); form.append("file", file.files[0]); form.append("name", name.value || file.files[0].name.replace(/\.zip$/i, ""));
            project = await api("/projects/import/archive", { method: "POST", form });
          }
          msg.textContent = ""; watch(project);
        } catch (err) { flash(msg, err.message, false); }
      } }, "Import"), status),
    importExportCard());
}

// A project exported from this system (here or on another installation): it becomes a new project.
function importExportCard() {
  const file = h("input", { type: "file", accept: ".zip,application/zip", "aria-label": T("Project export") });
  const msg = h("p", { role: "status" });
  const button = h("button", { onclick: async () => {
    if (!file.files.length) return flash(msg, T("Choose a project export (.zip)"), false);
    const form = new FormData(); form.append("file", file.files[0]);
    button.disabled = true; msg.className = "muted"; msg.textContent = T("Importing…");
    try {
      const project = await api("/projects/import/export-archive", { method: "POST", form });
      flash(msg, `${T("Imported as")} “${project.name}”`, true);
      await loadProjects(project.id);
    } catch (err) { flash(msg, err.message, false); } finally { button.disabled = false; }
  } }, "Import the project");
  return h("div", { class: "card stack" }, h("h2", {}, "Import an exported project"),
    h("p", { class: "muted" }, "A file made with Export project (here or on another installation of this system) becomes a new project with all its requirements, analyses, backlog, sprints, designs, history and files. Members are matched by username; repository credentials are not carried."),
    h("label", {}, T("Project export"), file), button, msg);
}

// --- system backups (admins) --------------------------------------------------------------------------------------
async function renderBackups(view) {
  const v = state.view;
  const list = await api("/backups");
  if (v !== state.view) return;
  const msg = h("p", { role: "status" });
  const label = h("input", { placeholder: T("Label (optional), e.g. before-upgrade"), maxlength: "40", "aria-label": T("Label") });
  const size = (n) => n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
  const busy = (on, text) => { view.querySelectorAll("button").forEach((b) => { b.disabled = on; }); if (text) { msg.className = "muted"; msg.textContent = text; } };
  const restore = async (doRestore) => {
    const typed = prompt(T("This replaces the whole database and all project files with the backup's. A backup of the current state is taken first, and everyone may need to sign in again. Type RESTORE to continue."));
    if (typed === null) return;
    busy(true, T("Restoring… do not close the page"));
    try {
      const r = await doRestore(typed);
      busy(false);
      flash(msg, `${T("Restored")}: ${r.restored} · ${r.rows} ${T("rows")}, ${r.files} ${T("files")} · ${T("the state before it was saved as")} ${r.safety_backup}`, true);
      await loadProjects();
      setTimeout(() => renderBackups(view), 1500);
    } catch (err) { busy(false); flash(msg, err.message, false); }
  };
  const upload = h("input", { type: "file", accept: ".zip,application/zip", "aria-label": T("Backup file") });
  view.replaceChildren(h("h1", {}, "Backups"),
    h("div", { class: "card stack" }, h("h3", {}, "Back up the whole system"),
      h("p", { class: "muted" }, "Every table of the database (projects, requirements, analyses, backlog, sprints, designs, history, users, roles, settings, credentials encrypted as stored) and every file of the workspace (repositories, designs, uploads, deliverables), in one archive saved on the server. Download it to keep a copy elsewhere."),
      h("div", { class: "row wrap" }, label, h("button", { onclick: async () => {
        busy(true, T("Backing up…"));
        const form = new FormData(); form.append("label", label.value.trim());
        try { const b = await api("/backups", { method: "POST", form }); busy(false); flash(msg, `${T("Saved")}: ${b.name} (${size(b.size)})`, true); renderBackups(view); }
        catch (err) { busy(false); flash(msg, err.message, false); }
      } }, "Create a backup now")), msg),
    h("div", { class: "card" }, h("h3", {}, "Saved backups"),
      list.length ? h("table", { class: "compact" }, h("thead", {}, h("tr", {}, ...["Backup", "Made", "By", "Contents", "Size", ""].map((x) => h("th", {}, T(x))))),
        h("tbody", {}, ...list.map((b) => h("tr", {},
          h("td", {}, h("code", {}, b.name), b.label ? h("div", { class: "muted small" }, b.label) : null),
          h("td", {}, b.created_at ? new Date(b.created_at).toLocaleString() : "–"), h("td", {}, b.created_by || "–"),
          h("td", { class: "small" }, `${b.projects.length} ${T("projects")} · ${b.rows} ${T("rows")} · ${b.files} ${T("files")}`,
            b.projects.length ? h("div", { class: "muted small", dir: "auto" }, b.projects.map((p) => p.name).join("، ").slice(0, 160)) : null),
          h("td", {}, size(b.size)),
          h("td", { class: "row" },
            h("button", { class: "ghost small", onclick: () => download(`/backups/${b.name}`, b.name) }, "↓ Download"),
            h("button", { class: "danger small", onclick: () => restore(async (confirm) => { const f = new FormData(); f.append("confirm", confirm); return api(`/backups/${b.name}/restore`, { method: "POST", form: f }); }) }, "Restore"),
            h("button", { class: "ghost small", onclick: async () => { if (!confirm(`${T("Delete this backup? It cannot be undone.")}\n${b.name}`)) return;
              try { await api(`/backups/${b.name}`, { method: "DELETE" }); renderBackups(view); } catch (err) { flash(msg, err.message, false); } } }, "Delete"))))))
        : h("p", { class: "muted" }, "No backup yet.")),
    h("div", { class: "card stack" }, h("h3", {}, "Restore from a file"),
      h("p", { class: "muted" }, "A backup downloaded earlier (from this or another installation with the same version). It is also kept with the saved backups."),
      h("label", {}, T("Backup file"), upload),
      h("button", { class: "danger", onclick: () => { if (!upload.files.length) return flash(msg, T("Choose a backup file (.zip)"), false);
        restore(async (confirm) => { const f = new FormData(); f.append("file", upload.files[0]); f.append("confirm", confirm); return api("/backups/restore-upload", { method: "POST", form: f }); }); } }, "Restore from this file")));
}

async function renderSettings(view) {
  const v = state.view;
  const s = await api("/settings/effective");
  if (v !== state.view) return;
  const group = (title, obj) => h("div", { class: "card" }, h("h3", {}, title), h("table", {}, h("tbody", {},
    ...Object.entries(obj).map(([k, val]) => h("tr", {}, h("th", {}, k), h("td", {}, h("code", {}, val === null || val === "" ? "–" : typeof val === "object" ? JSON.stringify(val) : String(val))))))));
  const msg = h("p", { class: "error", role: "alert" });
  const cname = h("input", { placeholder: "Name", "aria-label": "Credential name" });
  const host = h("select", { "aria-label": "Host" }, ...["github.com", "gitlab.com", "bitbucket.org"].map((x) => h("option", {}, x)));
  const token = h("input", { type: "password", autocomplete: "off", placeholder: "Access token", "aria-label": "Access token" });
  const creds = h("div", { class: "card" }, h("h3", {}, "Repository credentials"),
    h("p", { class: "muted" }, "Tokens for private repositories and GitHub releases. Stored encrypted; never shown again (only the last characters)."),
    s.credentials.length ? h("table", {}, h("tbody", {}, ...s.credentials.map((c) => h("tr", {}, h("td", {}, c.name), h("td", {}, c.host),
      h("td", {}, `…${c.token_hint}`), h("td", { class: "muted" }, c.last_used_at ? `${T("used")} ${when(c.last_used_at)}` : T("never used")),
      h("td", {}, h("button", { class: "ghost small danger", onclick: async () => {
        if (!confirm(T("Delete this credential? Projects using it lose access."))) return;
        try { await api(`/credentials/${c.id}`, { method: "DELETE" }); renderSettings(view); } catch (err) { flash(msg, err.message, false); }
      } }, "Delete")))))) : h("p", { class: "muted" }, "No credentials yet."),
    s.projects.credentials_encryption_key_set ? h("div", { class: "row" }, cname, host, token, h("button", { onclick: async () => {
      try { await api("/credentials", { method: "POST", body: { name: cname.value, host: host.value, token: token.value } }); token.value = ""; renderSettings(view); }
      catch (err) { flash(msg, err.message, false); }
    } }, "Add")) : h("p", { class: "muted" }, "Set CREDENTIALS_ENCRYPTION_KEY in .env to store tokens."), msg);
  const [status, scenarios] = await Promise.all([api("/models/status"), api("/simulation/scenarios")]);
  if (v !== state.view) return;
  const typeCards = h("div", { class: "card" }, h("h3", {}, "Models and agents"),
    h("p", { class: "muted" }, `${T("Agents use what you choose per run or per agent; without a choice:")} LLM_DEFAULT_MODE=${status.default_mode}`),
    h("div", { class: "type-grid" }, ...status.types.map((t) => h("div", { class: `story type-${t.ready ? "ready" : "off"}` },
      h("div", { class: "row" }, h("strong", { style: "flex:1" }, T(t.label)), statusBadge(t.ready ? "ready" : "not available")),
      h("p", { class: "muted small" }, t.detail),
      t.items.length ? h("ul", { class: "small" }, ...t.items.map((i) => h("li", { title: i.notes || "" }, i.ready ? "✓ " : "– ", i.label,
        i.version ? h("span", { class: "muted" }, ` · ${i.version}`) : null))) : null))));
  const smsg = h("p", { role: "alert" });
  const sliders = scenarios.map((sc) => {
    const input = h("input", { type: "range", min: 0, max: 100, step: 10, value: sc.percent, "aria-label": sc.label, style: "flex:1" });
    const out = h("output", {}, `${sc.percent}%`);
    input.addEventListener("input", () => { out.textContent = `${input.value}%`; });
    input.dataset.key = sc.key;
    return h("div", { class: "story" }, h("div", { class: "row" }, h("strong", { style: "flex:1" }, state.lang === "ar" ? sc.label_ar : sc.label), out),
      h("div", { class: "row" }, input), h("p", { class: "muted small" }, T(sc.effect)));
  });
  const scenarioCard = h("div", { class: "card" }, h("h3", {}, "Simulation failure scenarios"),
    h("p", { class: "muted" }, "Make simulated agents fail on purpose to watch how the platform recovers. Each scenario fails only the first attempt of what it targets. Keep them at 0% for normal use."),
    ...sliders, smsg, h("div", { class: "row" }, h("button", { onclick: async () => {
      const body = Object.fromEntries(sliders.map((el) => { const i = el.querySelector("input"); return [i.dataset.key, Number(i.value)]; }));
      try { await api("/simulation/scenarios", { method: "PUT", body }); flash(smsg, T("Saved."), true); } catch (err) { flash(smsg, err.message, false); }
    } }, "Save scenarios"), h("button", { class: "ghost", onclick: async () => {
      try { await api("/simulation/scenarios", { method: "PUT", body: {} }); renderSettings(view); } catch (err) { flash(smsg, err.message, false); }
    } }, "All to 0%")));
  view.replaceChildren(h("h1", {}, "Settings"),
    h("p", { class: "muted" }, "How this installation runs. These values come from .env; change them there and restart. Secrets are never shown, only whether they are set."),
    typeCards, scenarioCard, creds, group(T("Agents and models"), s.agents), group(T("Development agents"), s.development), group(T("Quality"), s.quality),
    group(T("Releases"), s.releases), group(T("Projects"), s.projects), group(T("Costs"), s.costs));
}

async function showTaskDetails(key) {
  const d = await api(`/projects/${state.project.id}/tasks/${key}/details`);
  const t = d.card, q = d.quality;
  const deps = (items) => items.length ? h("ul", {}, ...items.map((x) => h("li", {}, `${x.key} ${x.title} `, statusBadge(x.status)))) : h("p", { class: "muted" }, "None.");
  panel(`${key} · ${t.title}`,
    h("div", { class: "row" }, statusBadge(t.status), h("span", { class: "chip" }, taskType(t.type)), `${t.points} ${T("pts")}`,
      t.assignee ? `${T("Assignee")}: ${T(AGENT_NAMES[t.assignee] || t.assignee)}` : null, d.sprint ? h("span", { class: "chip" }, d.sprint) : null, byBadge(t.produced_by)),
    h("p", {}, d.description),
    h("p", { class: "muted" }, `${d.requirement} · ${d.story.key} ${d.story.title}: ${T(`As ${d.story.as_a}, I want ${d.story.i_want}, so that ${d.story.so_that}.`)}`),
    h("h3", {}, "Acceptance criteria"), h("ul", {}, ...d.acceptance_criteria.map((c) => h("li", {}, c))),
    h("div", { class: "grid-2col" }, h("div", {}, h("h3", {}, "Depends on"), deps(d.depends_on)), h("div", {}, h("h3", {}, "Needed by"), deps(d.dependents))),
    h("h3", {}, "Agent work"), d.executions.length ? h("ul", {}, ...d.executions.map((e) => h("li", {},
      h("button", { class: "ghost small", onclick: () => showExecution(e.id) }, `${T(AGENT_NAMES[e.agent_key])} · ${T(e.status)}`),
      ` ${when(e.created_at)} · ${e.attempts} ${T("attempt(s)")}` + (e.commit ? ` · ${e.commit.slice(0, 10)}` : "")))) : h("p", { class: "muted" }, "No agent has worked on it yet."),
    h("h3", {}, "Quality"), h("p", {}, `${T("Reviews")}: ${q.reviews.length} · ${T("Test runs")}: ${q.test_runs.length} · ${T("Bugs")}: ${q.bugs.length} · ${T("Failed review/test rounds")}: ${q.failed_rounds}/${q.max_failed_rounds} `,
      h("button", { class: "ghost small", onclick: () => showQuality(key) }, "Quality")),
    h("h3", {}, "History"), d.events.length ? h("ol", { class: "timeline" }, ...d.events.map((e) => h("li", {},
      h("span", { class: "muted small" }, when(e.at)), " ", statusBadge(e.from), " → ", statusBadge(e.to), ` ${T(AGENT_NAMES[e.actor] || e.actor)}`,
      e.note ? h("div", { class: "small" }, e.note.length > 300 ? e.note.slice(0, 300) + "…" : e.note) : null))) : h("p", { class: "muted" }, "No moves yet."),
    h("button", { class: "secondary", onclick: () => showText(`Task brief ${key}`, `/projects/${state.project.id}/tasks/${key}/brief`) }, "Brief"));
}

// --- users, roles, permissions ---------------------------------------------------------------------------
// Buttons carry data-perm; this hides what the user's role on the open project does not allow (the API enforces it too).
const can = (perm) => !state.access || state.access.permissions.includes(perm);
const gate = (perm, el) => { if (el) el.dataset.perm = perm; return el; };
const ROLE_LABEL = { owner: "Owner", manager: "Manager", analyst: "Analyst", developer: "Developer", viewer: "Viewer", admin: "Admin (all permissions)" };
const roleLabel = (key) => T(ROLE_LABEL[key] || key || "");
function applyPermissions(root) {
  if (!state.access) return;
  const nodes = root.matches?.("[data-perm]") ? [root] : [];
  nodes.push(...(root.querySelectorAll ? root.querySelectorAll("[data-perm]") : []));
  for (const el of nodes) if (!can(el.dataset.perm)) el.hidden = true;
}
new MutationObserver((records) => records.forEach((r) => r.addedNodes.forEach((n) => n.nodeType === 1 && applyPermissions(n))))
  .observe(document.getElementById("project-view"), { childList: true, subtree: true });
$("#account-link").addEventListener("click", () => openView("account"));

async function roles() { state.roles = state.roles || await api("/roles"); return state.roles; }
const roleName = (r) => (state.lang === "ar" && r.name_ar ? r.name_ar : T(r.name));

async function renderMembers(body) {
  const v = state.view;
  const [members, roleList, permissions] = await Promise.all([api(`/projects/${state.project.id}/members`), roles(), api("/permissions")]);
  if (v !== state.view) return;
  const manage = can("members.manage");
  const msg = h("p", { class: "error", role: "alert" });
  const roleSelect = (value, label) => h("select", { "aria-label": label }, ...roleList.map((r) => h("option", { value: r.key, selected: r.key === value }, roleName(r))));
  const rows = members.map((m) => {
    const select = roleSelect(m.role, `${T("Role of")} ${m.username}`);
    select.disabled = !manage;
    select.addEventListener("change", async () => {
      try { await api(`/projects/${state.project.id}/members/${m.user_id}`, { method: "PATCH", body: { role: select.value } }); renderMembers(body); }
      catch (err) { flash(msg, err.message, false); select.value = m.role; }
    });
    return h("tr", {}, h("td", {}, h("strong", {}, m.display_name), h("div", { class: "muted small" }, `@${m.username}` + (m.is_active ? "" : ` · ${T("deactivated")}`))),
      h("td", {}, select), h("td", { class: "muted small" }, `${T("added by")} ${m.added_by} · ${when(m.added_at)}`),
      h("td", {}, manage || m.user_id === state.me.id ? h("button", { class: "ghost small danger", onclick: async () => {
        if (!confirm(T(m.user_id === state.me.id ? "Leave this project?" : "Remove this member from the project?"))) return;
        try { await api(`/projects/${state.project.id}/members/${m.user_id}`, { method: "DELETE" }); m.user_id === state.me.id ? loadProjects() : renderMembers(body); }
        catch (err) { flash(msg, err.message, false); }
      } }, m.user_id === state.me.id ? "Leave" : "Remove") : null));
  });
  const who = h("input", { placeholder: "Username", "aria-label": "Username to add", list: "user-directory" });
  const directory = h("datalist", { id: "user-directory" });
  who.addEventListener("input", async () => {
    if (who.value.length < 1) return;
    const found = await api(`/users/directory?q=${encodeURIComponent(who.value)}`).catch(() => []);
    directory.replaceChildren(...found.filter((u) => !members.some((m) => m.user_id === u.id)).map((u) => h("option", { value: u.username }, u.display_name)));
  });
  const newRole = roleSelect("viewer", "Role for the new member");
  const add = manage ? h("div", { class: "row" }, who, directory, newRole, h("button", { onclick: async () => {
    try { await api(`/projects/${state.project.id}/members`, { method: "POST", body: { username: who.value.trim(), role: newRole.value } }); renderMembers(body); }
    catch (err) { flash(msg, err.message, false); }
  } }, "Add member")) : null;
  const matrix = h("table", { class: "matrix" }, h("thead", {}, h("tr", {}, h("th", {}, "Permission"), ...roleList.map((r) => h("th", {}, roleName(r))))),
    h("tbody", {}, ...permissions.map((p) => h("tr", {}, h("td", {}, state.lang === "ar" ? p.label_ar : p.label),
      ...roleList.map((r) => h("td", { class: "center" }, r.permissions.includes(p.key) ? "✓" : ""))))));
  body.replaceChildren(h("div", { class: "card" }, h("h2", {}, "Members"),
    h("p", { class: "muted" }, `${T("Your role")}: ${roleLabel(state.access.role)}. ` + T("Each member has one role on this project; the role decides what they can do. Admins can do everything.")),
    h("table", {}, h("tbody", {}, ...rows)), add, msg),
    h("details", { class: "card" }, h("summary", {}, "What each role can do"), matrix));
}

async function renderUsers(view) {
  const v = state.view;
  const users = await api("/users");
  if (v !== state.view) return;
  const msg = h("p", { class: "error", role: "alert" });
  const f = { username: h("input", { placeholder: "Username", "aria-label": "Username" }), name: h("input", { placeholder: "Display name", "aria-label": "Display name" }),
    email: h("input", { placeholder: "Email (optional)", "aria-label": "Email", type: "email" }),
    password: h("input", { placeholder: "Initial password (10+ characters)", "aria-label": "Initial password", type: "password", autocomplete: "new-password" }),
    type: h("select", { "aria-label": "User type" }, h("option", { value: "member" }, "Member"), h("option", { value: "admin" }, "Admin")),
    create: h("input", { type: "checkbox", checked: true, style: "width:auto" }) };
  const row = (u) => h("tr", { class: u.is_active ? "" : "inactive" },
    h("td", {}, h("strong", {}, u.display_name), h("div", { class: "muted small" }, `@${u.username}${u.email ? ` · ${u.email}` : ""}`)),
    h("td", {}, u.user_type === "admin" ? h("span", { class: "chip q-running" }, T("Admin")) : T("Member")),
    h("td", {}, u.can_create_projects || u.user_type === "admin" ? "✓" : "–"), h("td", {}, String(u.projects)),
    h("td", {}, u.is_active ? statusBadge("active") : statusBadge("deactivated")), h("td", { class: "muted small" }, when(u.last_login_at)),
    h("td", {}, h("button", { class: "ghost small", onclick: () => showUser(u.id, view) }, "Manage")));
  view.replaceChildren(h("h1", {}, "Users"),
    h("p", { class: "muted" }, "Admins manage users, roles, settings and credentials, and see every project. Members see only the projects they belong to, with the permissions of their role there."),
    h("div", { class: "card" }, h("table", {}, h("thead", {}, h("tr", {}, ...["User", "Type", "Can create projects", "Projects", "Status", "Last sign-in", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...users.map(row)))),
    h("div", { class: "card stack" }, h("h3", {}, "New user"), h("div", { class: "grid-2col" }, f.username, f.name, f.email, f.password),
      h("div", { class: "row" }, h("label", {}, "Type", f.type), h("label", { class: "row" }, f.create, "Can create projects")), msg,
      h("button", { onclick: async () => {
        try { await api("/users", { method: "POST", body: { username: f.username.value.trim(), display_name: f.name.value.trim(), email: f.email.value || null,
          password: f.password.value, user_type: f.type.value, can_create_projects: f.create.checked } }); renderUsers(view); }
        catch (err) { flash(msg, err.message, false); }
      } }, "Create user")));
}

async function showUser(id, view) {
  setParams({ user: id });
  const u = await api(`/users/${id}`);
  const msg = h("p", { class: "error", role: "alert" });
  const name = h("input", { value: u.display_name, "aria-label": "Display name" });
  const email = h("input", { value: u.email || "", "aria-label": "Email", type: "email" });
  const type = h("select", { "aria-label": "User type" }, h("option", { value: "member", selected: u.user_type === "member" }, "Member"), h("option", { value: "admin", selected: u.user_type === "admin" }, "Admin"));
  const create = h("input", { type: "checkbox", checked: u.can_create_projects, style: "width:auto" });
  const password = h("input", { type: "password", autocomplete: "new-password", placeholder: "New password (10+ characters)", "aria-label": "New password" });
  const save = (body) => async () => { try { await api(`/users/${id}`, { method: "PATCH", body }); renderUsers(view); showUser(id, view); } catch (err) { flash(msg, err.message, false); } };
  panel(`${u.display_name} · @${u.username}`,
    h("div", { class: "grid-2col" }, h("label", {}, "Display name", name), h("label", {}, "Email", email), h("label", {}, "Type", type),
      h("label", { class: "row" }, create, "Can create projects")),
    h("div", { class: "row" }, h("button", { onclick: save({ display_name: name.value, email: email.value || null, user_type: type.value, can_create_projects: create.checked }) }, "Save"),
      u.is_active ? h("button", { class: "danger", onclick: save({ is_active: false }) }, "Deactivate (signs out everywhere)") : h("button", { class: "secondary", onclick: save({ is_active: true }) }, "Reactivate")),
    h("div", { class: "row" }, password, h("button", { class: "secondary", onclick: async () => {
      try { await api(`/users/${id}/password`, { method: "POST", body: { password: password.value } }); password.value = ""; flash(msg, T("Password changed; the user's sessions were signed out."), true); }
      catch (err) { flash(msg, err.message, false); }
    } }, "Set password")), msg,
    h("h3", {}, "Projects"), u.memberships.length ? h("ul", {}, ...u.memberships.map((m) => h("li", {}, `${m.project} · ${roleLabel(m.role)}`))) : h("p", { class: "muted" }, "Not a member of any project."));
}

async function renderRoles(view) {
  const v = state.view;
  state.roles = null;
  const [roleList, permissions] = await Promise.all([roles(), api("/permissions")]);
  if (v !== state.view) return;
  const msg = h("p", { class: "error", role: "alert" });
  const boxes = (role) => permissions.map((p) => {
    const box = h("input", { type: "checkbox", style: "width:auto", checked: role ? role.permissions.includes(p.key) : p.key === "project.view",
      disabled: (role && role.builtin) || p.key === "project.view", "aria-label": p.label });
    box.dataset.key = p.key; return box;
  });
  const read = (cells) => cells.filter((b) => b.checked).map((b) => b.dataset.key);
  const cards = roleList.map((r) => {
    const cells = boxes(r);
    return h("div", { class: "story" }, h("div", { class: "row" }, h("strong", { style: "flex:1" }, `${roleName(r)} `, h("code", {}, r.key)),
      r.builtin ? h("span", { class: "chip" }, T("built-in")) : h("span", { class: "chip q-running" }, T("custom")), h("span", { class: "muted small" }, `${r.members} ${T("members")}`)),
      h("p", { class: "muted" }, r.description),
      h("div", { class: "perm-grid" }, ...permissions.map((p, i) => h("label", { class: "row small" }, cells[i], state.lang === "ar" ? p.label_ar : p.label))),
      r.builtin ? null : h("div", { class: "row" }, h("button", { class: "small", onclick: async () => {
        try { await api(`/roles/${r.key}`, { method: "PATCH", body: { name: r.name, description: r.description, permissions: read(cells) } }); renderRoles(view); }
        catch (err) { flash(msg, err.message, false); }
      } }, "Save"), h("button", { class: "small danger", onclick: async () => {
        try { await api(`/roles/${r.key}`, { method: "DELETE" }); renderRoles(view); } catch (err) { flash(msg, err.message, false); }
      } }, "Delete")));
  });
  const key = h("input", { placeholder: "key (e.g. qa_lead)", "aria-label": "Role key" });
  const name = h("input", { placeholder: "Name", "aria-label": "Role name" });
  const description = h("input", { placeholder: "What this role is for", "aria-label": "Role description" });
  const cells = boxes(null);
  view.replaceChildren(h("h1", {}, "Roles and permissions"),
    h("p", { class: "muted" }, "A role is a set of permissions on a project. Built-in roles cannot be changed; create custom roles for other needs. A member can only grant roles whose permissions they have themselves."),
    msg, ...cards,
    h("div", { class: "card stack" }, h("h3", {}, "New custom role"), h("div", { class: "row" }, key, name, description),
      h("div", { class: "perm-grid" }, ...permissions.map((p, i) => h("label", { class: "row small" }, cells[i], state.lang === "ar" ? p.label_ar : p.label))),
      h("button", { onclick: async () => {
        try { await api("/roles", { method: "POST", body: { key: key.value.trim(), name: name.value.trim(), description: description.value, permissions: read(cells) } }); renderRoles(view); }
        catch (err) { flash(msg, err.message, false); }
      } }, "Create role")));
}

async function renderAccount(view) {
  const me = await api("/auth/me");
  const msg = h("p", { role: "alert" });
  const current = h("input", { type: "password", autocomplete: "current-password", "aria-label": "Current password" });
  const next = h("input", { type: "password", autocomplete: "new-password", "aria-label": "New password" });
  view.replaceChildren(h("h1", {}, "My account"),
    h("div", { class: "card" }, h("p", {}, h("strong", {}, me.display_name), ` · @${me.username} · `, me.role === "admin" ? T("Admin") : T("Member"),
      me.can_create_projects ? ` · ${T("can create projects")}` : "")),
    h("div", { class: "card stack" }, h("h3", {}, "Change password"), h("label", {}, "Current password", current), h("label", {}, "New password (10+ characters)", next), msg,
      h("button", { onclick: async () => {
        try {
          const res = await api("/auth/password", { method: "POST", body: { current_password: current.value, new_password: next.value } });
          state.token = res.access_token; sessionStorage.setItem("token", state.token); current.value = next.value = "";
          flash(msg, T("Password changed. Your other sessions were signed out."), true);
        } catch (err) { flash(msg, err.message, false); }
      } }, "Change password")));
}
