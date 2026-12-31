// --- Resources: what the platform and each project use on this machine, and the actions to free it --------------
// (app/services/resources.py). The system page is for admins; each project has its own Resources tab.

const bytes = (n) => {
  if (n == null || n < 0) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"]; let i = 0, v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
};
const RS_STATE = { running: "🟢 running", exited: "⚪ stopped", created: "⚪ created", paused: "⏸ held", restarting: "🔄 restarting", dead: "🔴 dead", stopped: "⚪ stopped", "partly running": "🟡 partly running" };
const rsState = (s) => T(RS_STATE[s] || s || "–");

function rsBar(used, total) {
  const pct = total ? Math.min(100, Math.round(used / total * 100)) : 0;
  return h("div", { class: "rs-bar", title: `${pct}%` }, h("span", { style: `width:${pct}%`, class: pct > 85 ? "hot" : "" }));
}

function rsButton(label, run, { confirmText, cls = "ghost small", perm } = {}) {
  return h("button", { type: "button", class: cls, ...(perm ? { "data-perm": perm } : {}), onclick: async (ev) => {
    if (confirmText && !confirm(T(confirmText))) return;
    const b = ev.currentTarget; b.disabled = true;
    try { await run(); } catch (err) { alert(err.message); b.disabled = false; } } }, T(label));
}

VIEWS.resources = renderResources;

async function renderResources(view, fresh = false) {
  const marker = state.view;
  const data = await api(`/resources${fresh ? "?fresh=1" : ""}`);
  if (marker !== state.view) return;
  const again = (f = true) => { if (marker === state.view) renderResources(view, f); };
  const act = (kind, target, action) => api(kind === "image" ? `/resources/images/${target}/remove` : `/resources/containers/${target}/${action}`, { method: "POST" }).then(() => again());
  const d = data.docker;
  const archives = h("div", {});
  const containerRow = (c, own) => h("tr", {},
    h("td", {}, h("strong", {}, c.service || c.name), h("div", { class: "muted small" }, c.name)),
    h("td", {}, rsState(c.state)), h("td", {}, c.cpu_percent != null && c.state === "running" ? `${c.cpu_percent}%` : "–"),
    h("td", {}, c.memory_bytes ? bytes(c.memory_bytes) : "–"), h("td", { class: "small" }, c.image),
    h("td", {}, own ? h("span", { class: "muted small" }, T("runs this website")) : h("div", { class: "row" },
      c.state === "running" ? rsButton("⏸ Hold", () => act("container", c.id, "pause")) : null,
      c.state === "paused" ? rsButton("▶ Resume", () => act("container", c.id, "unpause")) : null,
      c.state === "running" ? rsButton("■ Stop", () => act("container", c.id, "stop"), { confirmText: "Stop this container? Its data stays." }) : null,
      ["exited", "created"].includes(c.state) ? rsButton("▶ Start", () => act("container", c.id, "start")) : null,
      ["running", "exited"].includes(c.state) ? rsButton("↻ Restart", () => act("container", c.id, "restart")) : null,
      c.state !== "running" ? rsButton("🗑 Remove", () => act("container", c.id, "remove"), { confirmText: "Remove this container? Its volumes (data) stay; bring it back on the machine with docker compose up." }) : null)));
  const containerTable = (rows, own) => h("table", { class: "rs-table" },
    h("thead", {}, h("tr", {}, ...["Service", "State", "CPU", "Memory", "Image", ""].map((x) => h("th", {}, T(x))))),
    h("tbody", {}, ...rows.map((c) => containerRow(c, own))));
  view.replaceChildren(
    h("div", { class: "row rs-title" }, h("h1", {}, `📊 ${T("Resources")}`),
      h("button", { type: "button", class: "ghost", onclick: () => again(true) }, `↻ ${T("Refresh")}`)),
    h("p", { class: "muted" }, T("What the platform uses on this machine: disk, instances, the agents' sandboxes, images, volumes and each project. The instance that runs this website, the volumes (databases) and the repositories are not changed from here.")),
    h("div", { class: "card" }, h("h3", {}, T("Disk")),
      ...data.disk.map((x) => h("div", { class: "rs-disk" }, h("div", { class: "small" }, h("code", {}, x.path), ` — ${bytes(x.used_bytes)} ${T("used of")} ${bytes(x.total_bytes)}, ${bytes(x.free_bytes)} ${T("free")}`), rsBar(x.used_bytes, x.total_bytes))),
      d.totals ? h("p", { class: "small" }, `Docker: ${T("images")} ${bytes(d.totals.images_bytes)} · ${T("containers")} ${bytes(d.totals.containers_bytes)} · ${T("volumes")} ${bytes(d.totals.volumes_bytes)} · ${T("build cache")} ${bytes(d.totals.build_cache_bytes)}`) : null,
      h("p", { class: "small" }, `${T("Projects")}: ${bytes(data.total_project_bytes)}`)),
    !d.enabled ? h("p", { class: "card warn-box" }, T("This installation runs the agents' commands without Docker (EXECUTION_BACKEND=process): only disk and projects are shown.")) :
      !d.available ? h("p", { class: "card bad-box" }, `${T("The executor did not answer")}: ${d.error || ""}`) : null,
    ...data.instances.map((i) => h("div", { class: `card rs-instance${i.own ? " own" : ""}` },
      h("div", { class: "row" }, h("h3", {}, `${i.own ? "🏠 " : ""}${i.name}`), h("span", { class: "chip" }, rsState(i.state)),
        h("span", { class: "muted small" }, `CPU ${i.cpu_percent}% · ${T("memory")} ${bytes(i.memory_bytes)} · ${T("data")} ${bytes(i.volumes_bytes)}`)),
      i.own ? h("p", { class: "muted small" }, T("This instance runs this website: control it on the machine (docker compose or tools/instances.sh).")) : null,
      containerTable(i.containers, i.own),
      i.volumes.length ? h("details", {}, h("summary", { class: "small" }, `${T("Volumes")} (${i.volumes.length})`),
        ...i.volumes.map((v) => h("div", { class: "small" }, h("code", {}, v.name), ` ${bytes(v.size_bytes)}`))) : null)),
    data.sandboxes.length ? h("div", { class: "card" }, h("h3", {}, `${T("Agents' sandboxes")} (${data.sandboxes.length})`),
      h("table", { class: "rs-table" }, h("tbody", {}, ...data.sandboxes.map((c) => h("tr", {},
        h("td", {}, h("code", {}, c.name)), h("td", {}, rsState(c.state)), h("td", {}, c.cpu_percent != null ? `${c.cpu_percent}%` : "–"),
        h("td", {}, bytes(c.memory_bytes)), h("td", { class: "small" }, c.image), h("td", { class: "small" }, c.instance),
        h("td", {}, rsButton("🗑 Remove", () => act("container", c.id, "remove"), { confirmText: "Stop and remove this sandbox? The agent's command in it fails." }))))))) : null,
    d.available ? h("div", { class: "card" }, h("h3", {}, `${T("Images")} (${data.images.length})`),
      h("table", { class: "rs-table" }, h("thead", {}, h("tr", {}, ...["Image", "Size", "Used by", ""].map((x) => h("th", {}, T(x))))),
        h("tbody", {}, ...data.images.map((i) => h("tr", {},
          h("td", { class: "small" }, i.tags.length ? i.tags.join(", ") : h("span", { class: "muted" }, `<${T("no name")}> ${i.id}`)),
          h("td", {}, bytes(i.size_bytes)),
          h("td", { class: "small" }, [...i.used_by.map((n) => `📦 ${n}`), ...i.projects.map((n) => `📁 ${n}`)].join(", ") || h("span", { class: "muted" }, T("unused"))),
          h("td", {}, i.removable ? rsButton("🗑 Remove", () => act("image", i.id, "remove"), { confirmText: "Remove this image? A technology's environment can be built again from its profile." }) : null)))))) : null,
    h("div", { class: "card" }, h("h3", {}, `${T("Projects")} (${data.projects.length})`),
      h("table", { class: "rs-table" }, h("thead", {}, h("tr", {}, ...["Project", "State", "Disk", "Technology", "Working now", "Sandboxes"].map((x) => h("th", {}, T(x))))),
        h("tbody", {}, ...data.projects.map((p) => h("tr", {},
          h("td", {}, h("a", { href: "#", onclick: async (e) => { e.preventDefault(); openProject(await api(`/projects/${p.id}`), "resources"); } }, p.name)),
          h("td", { class: "small" }, rsProjectState(p.status === "paused" ? (p.released ? "released" : "stopped") : p.status)),
          h("td", {}, bytes(p.bytes)), h("td", { class: "small" }, p.technology || "–"),
          h("td", {}, p.running ? `🔨 ${p.running}` : "–"), h("td", {}, p.sandboxes || "–")))))),
    archives);
  rsArchives(archives, () => again(false));
}

const RS_PROJECT = { active: "🟢 Active", stopped: "⏸ Stopped", released: "💤 Released (data kept)", archived: "📦 Archived" };
const rsProjectState = (s) => T(RS_PROJECT[s] || s);

// backups of removed projects: restore one as a project again, or delete it
async function rsArchives(box, again) {
  let items;
  try { items = await api("/project-archives"); } catch { return; }
  if (!items.length) { box.replaceChildren(); return; }
  box.className = "card";
  box.replaceChildren(h("h3", {}, `🗄 ${T("Backups of removed projects")} (${items.length})`),
    h("p", { class: "muted small" }, T("Each one holds the whole project: its data, its Git repository, its files and releases. Restoring makes it a project again.")),
    h("table", { class: "rs-table" }, h("tbody", {}, ...items.map((a) => h("tr", {},
      h("td", {}, h("strong", {}, a.project?.name || a.name), h("div", { class: "muted small" }, h("code", {}, a.name))),
      h("td", {}, bytes(a.size)), h("td", { class: "small" }, a.created_at ? new Date(a.created_at).toLocaleString() : "–"),
      h("td", {}, h("div", { class: "row" },
        rsButton("↩ Restore", async () => { const p = await api(`/project-archives/${encodeURIComponent(a.name)}/restore`, { method: "POST" }); alert(`${T("Restored")}: ${p.name}`); again(); }),
        rsButton("🗑 Delete", async () => { await api(`/project-archives/${encodeURIComponent(a.name)}`, { method: "DELETE" }); again(); },
          { confirmText: "Delete this backup for good? The project cannot be restored without it." }))))))));
}

TABS.resources = () => renderProjectResources;

async function renderProjectResources(body) {
  const marker = state.view, pid = state.project.id;
  const u = await api(`/projects/${pid}/resources`);
  if (marker !== state.view) return;
  const again = () => { if (marker === state.view) renderProjectResources(body); };
  const run = (action) => api(`/projects/${pid}/resources/${action}`, { method: "POST" }).then((r) => {
    if (r.freed_bytes != null) alert(`${T("Freed")}: ${bytes(r.freed_bytes)} (${r.removed.length} ${T("working copies")})`);
    again(); });
  const busy = u.work.runs.length + u.work.executions;
  const lc = u.lifecycle;
  const call = (path, opts) => api(`/projects/${pid}${path}`, { method: "POST", ...(opts || {}) });
  const freed = (r) => { if (r.freed_bytes != null) alert(`${T("Freed")}: ${bytes(r.freed_bytes)}${r.image?.removed ? ` (${T("with the image")} ${r.image.image})` : r.image?.reason ? ` · ${T("image kept")}: ${r.image.reason}` : ""}`); };
  const removeImage = h("input", { type: "checkbox", style: "width:auto" });
  const keepBackup = h("input", { type: "checkbox", style: "width:auto", checked: true });
  const days = h("input", { type: "number", min: 0, max: 365, value: lc.auto_release_days, style: "width:6em", "aria-label": T("Days without activity") });
  const stateCard = h("div", { class: `card${lc.state === "active" ? "" : " warn-box"}` },
    h("div", { class: "row" }, h("h3", {}, `${T("Project state")}: ${rsProjectState(lc.state)}`),
      h("span", { class: "muted small" }, lc.last_activity ? `${T("Last activity")}: ${new Date(lc.last_activity).toLocaleString()}` : "")),
    lc.state === "stopped" ? h("p", { class: "small" }, T("Stopped: nothing runs and nothing new starts for this project until you resume it. Everything is kept.")) : null,
    lc.state === "released" ? h("p", { class: "small" }, T("Released: its working copies and sandboxes were removed to free the machine. Its data is kept (backlog and history, the Git repository, the project folder and releases); resuming makes the working copies again when they are needed.")) : null,
    h("div", { class: "row wrap" },
      lc.state === "active" ? rsButton("⏸ Stop the project", () => call("/resources/stop_project").then(again),
        { cls: "", perm: "project.edit", confirmText: "Stop every analysis, sprint run and agent of this project, remove its sandboxes, and start nothing new until it is resumed? Everything is kept." }) : null,
      lc.state !== "active" && lc.state !== "archived" ? rsButton("▶ Resume the project", () => call("/resources/resume").then(again), { cls: "", perm: "project.edit" }) : null,
      lc.state !== "released" ? h("span", { class: "row" }, rsButton("💤 Release resources, keep data", () => call(`/resources/release?remove_image=${removeImage.checked}`).then((r) => { freed(r); again(); }),
        { cls: "ghost", perm: "project.edit", confirmText: "Stop the project and remove its working copies and sandboxes? Its data stays: backlog, history, Git repository, project folder and releases." }),
        h("label", { class: "row small" }, removeImage, `${T("also its technology's image if no other project uses it")}${u.docker.image_bytes ? ` (${bytes(u.docker.image_bytes)})` : ""}`)) : null),
    h("details", {}, h("summary", { class: "small" }, `🗑 ${T("Remove the project from this machine")}`),
      h("p", { class: "small" }, T("Releases the project, saves a backup of everything (data, Git repository, files, releases) in the platform's backups, then deletes the project and its files. Restore it later from Resources › Backups of removed projects.")),
      h("label", { class: "row small" }, keepBackup, T("Keep a backup to restore later (recommended)")),
      rsButton("🗑 Remove the project", async () => {
        let confirmName = "";
        if (!keepBackup.checked) {
          confirmName = prompt(T("Without a backup the project is deleted for good. Type its name to confirm:")) || "";
          if (confirmName !== u.project.name) return;
        } else if (!confirm(T("Back up and remove this project from this machine?"))) return;
        const r = await call("/remove", { body: { keep_backup: keepBackup.checked, confirm: confirmName } });
        alert(r.backup ? `${T("Removed. Backup")}: ${r.backup.name} (${bytes(r.backup.size)})` : T("Removed for good."));
        location.hash = ""; location.reload();
      }, { cls: "danger small", perm: "members.manage" })),
    h("div", { class: "row small", style: "margin-top:8px" }, T("Release its resources automatically after"), days, T("days without activity (0 = never)"),
      rsButton("Save", () => api(`/projects/${pid}/resources/settings`, { method: "PUT", body: { auto_release_days: Number(days.value) || 0 } }).then(again), { perm: "project.edit" })));
  body.replaceChildren(
    stateCard,
    h("div", { class: "card" }, h("div", { class: "row" }, h("h3", {}, `📊 ${T("Resources")}: ${bytes(u.total_bytes)}`),
      h("button", { type: "button", class: "ghost small", onclick: again }, `↻ ${T("Refresh")}`)),
      h("div", { class: "rs-cards" },
        h("div", {}, h("div", { class: "muted small" }, T("Project folder")), h("strong", {}, bytes(u.folder.bytes)), h("div", { class: "muted small" }, `${u.folder.files} ${T("files")}`)),
        h("div", {}, h("div", { class: "muted small" }, T("Agents' working copies")), h("strong", {}, bytes(u.working.bytes)), h("div", { class: "muted small" }, `${u.worktrees.length} · ${bytes(u.cleanable_bytes)} ${T("can be cleaned")}`)),
        h("div", {}, h("div", { class: "muted small" }, T("AI usage")), h("strong", {}, `${u.ai.calls} ${T("calls")}`), h("div", { class: "muted small" }, `${(u.ai.input_tokens + u.ai.output_tokens).toLocaleString()} ${T("tokens")}`)),
        h("div", {}, h("div", { class: "muted small" }, T("Working now")), h("strong", {}, busy ? `🔨 ${busy}` : T("idle")), h("div", { class: "muted small" }, `${u.docker.sandboxes.length} ${T("sandboxes")}`)))),
    h("div", { class: "card" }, h("h3", {}, T("Actions")),
      h("div", { class: "row" },
        rsButton("■ Stop its work", () => run("stop_work"), { confirmText: "Stop every analysis, sprint run and developer agent of this project?", cls: "", perm: "project.edit" }),
        u.docker.enabled ? rsButton("🧹 Stop its sandboxes", () => run("stop_sandboxes"), { confirmText: "Stop and remove this project's running sandboxes?", cls: "ghost", perm: "project.edit" }) : null,
        rsButton("🧹 Clean finished working copies", () => run("clean"), { cls: "ghost", perm: "project.edit" }),
        rsButton("↺ Reset all working copies", () => run("reset_worktrees"), { cls: "ghost", perm: "project.edit",
          confirmText: "Remove every working copy not in use? Committed work stays in Git; uncommitted changes in them are lost. Each one is made again when needed." })),
      h("p", { class: "muted small" }, T("Working copies are the folders the agents work in (one per task, sprint and build); Git keeps everything committed, so a removed copy is made again when needed."))),
    h("div", { class: "card" }, h("h3", {}, T("Project folder")), h("p", {}, h("code", { class: "small" }, u.folder.path)),
      h("table", { class: "rs-table" }, h("tbody", {}, ...u.folder.parts.map((x) => h("tr", {}, h("td", {}, h("code", {}, x.name)),
        h("td", {}, `${bytes(x.bytes)}${x.complete ? "" : "+"}`), h("td", { class: "muted small" }, `${x.files} ${T("files")}`)))))),
    u.worktrees.length ? h("div", { class: "card" }, h("h3", {}, T("Agents' working copies")),
      h("table", { class: "rs-table" }, h("thead", {}, h("tr", {}, ...["Copy", "Size", "Task", ""].map((x) => h("th", {}, T(x))))),
        h("tbody", {}, ...u.worktrees.map((w) => h("tr", {}, h("td", {}, h("code", {}, w.path)), h("td", {}, bytes(w.bytes)),
          h("td", { class: "small" }, w.task_status ? T(w.task_status) : "–"),
          h("td", { class: "small" }, w.in_use ? `🔨 ${T("in use")}` : w.finished ? T("can be cleaned") : "")))))) : null,
    h("div", { class: "card" }, h("h3", {}, T("Technology and sandboxes")),
      h("p", {}, `${u.docker.technology || T("not chosen")}${u.docker.image ? ` · ${u.docker.image}` : ""}${u.docker.image_bytes ? ` (${bytes(u.docker.image_bytes)})` : ""}`),
      u.docker.sandboxes.length ? h("ul", {}, ...u.docker.sandboxes.map((c) => h("li", { class: "small" }, `${c.name} · ${rsState(c.state)} · ${c.cpu_percent ?? "–"}% · ${bytes(c.memory_bytes)}`)))
        : h("p", { class: "muted small" }, u.docker.enabled ? T("No sandbox is running for this project.") : T("This installation runs the agents' commands without Docker."))),
    h("div", { class: "card" }, h("h3", {}, T("Database")),
      h("p", { class: "small" }, Object.entries(u.database).map(([k, v]) => `${T(k.replace("_", " "))}: ${v}`).join(" · "))));
}
