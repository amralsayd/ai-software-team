// --- Testing rules: what the project's tests must and must not do, by technology, topic and priority ----------------
// (app/services/testing_rules.py). The project's level decides which rules the agents follow: that tier and below.

const TR_TIER_ICON = { basic: "🟢", important: "🔵", advanced: "🟣", professional: "🟠", legendary: "🔴" };
const TR_SOURCE = { platform: "Platform", learned: "Learned", owner: "Project" };
const TR_TECH = { general: "All technologies", flutter: "Flutter", web: "Website", python: "Python" };

TABS.rules = () => renderTestingRules;

async function renderTestingRules(body) {
  const marker = state.view, pid = state.project.id;
  const data = await api(`/projects/${pid}/testing-rules`);
  if (marker !== state.view) return;
  const again = () => { if (marker === state.view) renderTestingRules(body); };
  const msg = h("p", { class: "error", role: "alert" });
  const call = (path, method, payload) => api(`/projects/${pid}/testing-rules${path}`, { method, body: payload })
    .then(again).catch((err) => flash(msg, err.message, false));
  const tierRank = Object.fromEntries(data.tiers.map((t, i) => [t.key, i]));
  const levels = h("div", { class: "tr-levels", role: "radiogroup", "aria-label": T("Testing level") }, ...data.tiers.map((t) =>
    h("button", { type: "button", class: `tr-level${t.key === data.level ? " on" : ""}`, "aria-pressed": String(t.key === data.level),
      "data-perm": "project.edit", onclick: () => call("/level", "PUT", { level: t.key }) },
      `${TR_TIER_ICON[t.key]} ${T(t.label)}`)));
  const proposed = data.rules.filter((r) => r.status === "proposed");
  const rows = (rules) => h("table", { class: "tr-table" }, h("tbody", {}, ...rules.map((r) => {
    const tier = h("select", { "aria-label": T("Priority"), "data-perm": "project.edit",
      onchange: () => call(`/${r.id}`, "PATCH", { tier: tier.value }) },
      ...data.tiers.map((t) => h("option", { value: t.key, selected: t.key === r.tier }, `${TR_TIER_ICON[t.key]} ${T(t.label)}`)));
    const on = h("input", { type: "checkbox", style: "width:auto", checked: r.status === "active", "data-perm": "project.edit",
      title: T("On for this project"), onchange: () => call(`/${r.id}`, "PATCH", { status: on.checked ? "active" : "disabled" }) });
    return h("tr", { class: r.applied ? "applied" : "not-applied" },
      h("td", {}, on),
      h("td", { dir: "auto" }, r.text, h("div", { class: "muted small" },
        r.category ? h("span", { class: "chip" }, T(r.category)) : null, " ",
        h("span", { class: `chip src-${r.source}` }, T(TR_SOURCE[r.source] || r.source)),
        r.overridden ? h("span", { class: "chip warn-chip" }, `${T("changed for this project")} (${T("platform")}: ${T(r.platform_tier)})`) : null)),
      h("td", {}, tier),
      h("td", { class: "small" }, r.status !== "active" ? T("off") : r.applied ? `✔ ${T("applied")}` : T("above the level")),
      h("td", {}, r.overridden || r.source !== "platform" ? h("button", { type: "button", class: "ghost small", "data-perm": "project.edit",
        title: r.source === "platform" ? T("Back to the platform's version") : T("Delete this project rule"),
        onclick: () => call(`/${r.id}`, "DELETE") }, r.source === "platform" ? T("Reset") : "✕") : null));
  })));
  const byTech = {};
  for (const r of data.rules.filter((x) => x.status !== "proposed")) (byTech[r.technology] = byTech[r.technology] || []).push(r);
  const newText = h("textarea", { rows: 2, dir: "auto", placeholder: T("A rule the tests of this project must follow"), "aria-label": T("New rule") });
  const newTech = h("select", { "aria-label": T("Technology") }, ...data.technologies.map((t) => h("option", { value: t }, T(TR_TECH[t] || t))));
  const newTier = h("select", { "aria-label": T("Priority") }, ...data.tiers.map((t) => h("option", { value: t.key }, `${TR_TIER_ICON[t.key]} ${T(t.label)}`)));
  const newCat = h("input", { placeholder: T("Topic (e.g. Widget tests, Database)"), "aria-label": T("Topic") });
  body.replaceChildren(
    h("div", { class: "card" }, h("h3", {}, `🧪 ${T("Testing rules")}`),
      h("p", { class: "muted small" }, T("What the tests of this project must and must not do, by technology and priority. The level decides which rules the QA Engineer, the developers and the Tester follow: that level and the ones below. Basic keeps testing fast and cheap in tokens.")),
      levels,
      h("p", { class: "small" }, `${data.counts.applied} / ${data.counts.all} ${T("rules applied")}`,
        data.counts.proposed ? ` · ${data.counts.proposed} ${T("proposed by the platform")}` : "")),
    proposed.length ? h("div", { class: "card warn-box" }, h("h4", {}, `💡 ${T("Proposed by the platform")}`),
      h("p", { class: "muted small" }, T("Rules the platform learned from this project's development; accept the ones you want.")),
      ...proposed.map((r) => h("div", { class: "row tr-proposed" }, h("span", { dir: "auto", style: "flex:1" }, `${TR_TIER_ICON[r.tier]} ${r.text}`),
        h("button", { type: "button", class: "small", "data-perm": "project.edit", onclick: () => call(`/${r.id}`, "PATCH", { status: "active" }) }, T("Accept")),
        h("button", { type: "button", class: "ghost small", "data-perm": "project.edit", onclick: () => call(`/${r.id}`, "PATCH", { status: "disabled" }) }, T("Reject"))))) : null,
    ...Object.entries(byTech).map(([tech, rules]) => h("div", { class: "card" },
      h("h4", {}, T(TR_TECH[tech] || tech), h("span", { class: "muted small" }, ` · ${rules.filter((r) => r.applied).length} ${T("applied")}`)),
      ...data.tiers.filter((t) => rules.some((r) => r.tier === t.key)).map((t) => h("div", { class: `tr-tier${tierRank[t.key] > tierRank[data.level] ? " above" : ""}` },
        h("div", { class: "small tr-tier-title" }, `${TR_TIER_ICON[t.key]} ${T(t.label)}`), rows(rules.filter((r) => r.tier === t.key)))))),
    h("div", { class: "card", "data-perm": "project.edit" }, h("h4", {}, T("Add a rule for this project")),
      newText, h("div", { class: "row" }, newTech, newTier, newCat,
        h("button", { type: "button", onclick: () => call("", "POST", { technology: newTech.value, tier: newTier.value, category: newCat.value, text: newText.value }) }, T("Add")))),
    msg);
}
