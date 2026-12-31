"""Deliverables generated directly from the analysis data (no model call)."""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.schemas import question_text
from app.models.backlog import Concept, Feature, Task, TaskDependency, TraceLink
from app.models.project import Requirement
from app.models.workflow import WorkflowRun
from app.services.reports import traceability


@dataclass
class AnalysisData:
    requirement: Requirement
    run: WorkflowRun
    features: list[Feature]
    outputs: dict
    ref_map: dict
    deps: dict[str, list[str]] = field(default_factory=dict)  # task key -> keys it depends on
    concepts: list[Concept] = field(default_factory=list)
    concept_links: dict[str, list[str]] = field(default_factory=dict)  # concept name -> item keys

    @property
    def stories(self):
        return [s for f in self.features for s in f.stories]

    @property
    def tasks(self):
        return [t for s in self.stories for t in s.tasks]

    def key(self, ref: str) -> str:
        return self.ref_map.get(ref, ref)


def load(db: Session, requirement: Requirement, run: WorkflowRun) -> AnalysisData:
    features = db.scalars(select(Feature).where(Feature.workflow_run_id == run.id).order_by(Feature.key)).all()
    data = AnalysisData(requirement=requirement, run=run, features=list(features),
                        outputs=run.state_snapshot["outputs"], ref_map=run.state_snapshot.get("ref_map", {}))
    keys = {t.id: t.key for t in data.tasks}
    if keys:
        for dep in db.scalars(select(TaskDependency).where(TaskDependency.task_id.in_(keys))).all():
            data.deps.setdefault(keys[dep.task_id], []).append(keys.get(dep.depends_on_id, "?"))
    item_keys = {requirement.id: requirement.key, **{f.id: f.key for f in features},
                 **{s.id: s.key for s in data.stories}, **keys}
    links = db.scalars(select(TraceLink).where(TraceLink.source_type == "concept",
                                               TraceLink.target_id.in_(item_keys))).all() if item_keys else []
    concept_ids = {link.source_id for link in links}
    data.concepts = list(db.scalars(select(Concept).where(Concept.id.in_(concept_ids)).order_by(Concept.name)).all()) \
        if concept_ids else []
    names = {c.id: c.name for c in data.concepts}
    for link in links:
        data.concept_links.setdefault(names[link.source_id], []).append(item_keys[link.target_id])
    return data


# --- Excel ----------------------------------------------------------------------------------

HEADER_FILL = PatternFill("solid", fgColor="1F3864")


def _sheet(wb: Workbook, title: str, headers: list[str], rows: list[list]) -> None:
    ws = wb.create_sheet(title)
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
    for row in rows:
        ws.append(["\n".join(map(str, v)) if isinstance(v, list) else v for v in row])
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    for i, header in enumerate(headers, 1):
        values = [len(str(header))] + [max((len(line) for line in str(r[i - 1]).split("\n")), default=0)
                                        for r in rows if r[i - 1] is not None]
        ws.column_dimensions[get_column_letter(i)].width = min(max(values) + 2, 70)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")


def excel_workbook(data: AnalysisData, out: Path, db: Session) -> list[str]:
    po, sm = data.outputs["product_owner"], data.outputs["scrum_master"]
    wb = Workbook()
    overview = wb.active
    overview.title = "Overview"
    for label, value in [("Requirement", f"{data.requirement.key}: {data.requirement.title}"),
                         ("Description", data.requirement.description), ("Summary", po["summary"]),
                         ("Goals", "\n".join(po["goals"])), ("Sprint goal", sm["sprint_goal_suggestion"]),
                         ("Features", len(data.features)), ("Stories", len(data.stories)), ("Tasks", len(data.tasks)),
                         ("Total points", sum(t.estimate_points for t in data.tasks)),
                         ("Analysis status", data.requirement.analysis_status)]:
        overview.append([label, value])
    for cell in overview["A"]:
        cell.font = Font(bold=True)
    overview.column_dimensions["A"].width = 18
    overview.column_dimensions["B"].width = 100
    for row in overview.iter_rows():
        row[1].alignment = Alignment(wrap_text=True, vertical="top")

    _sheet(wb, "Stories", ["Feature", "Story", "Title", "As a", "I want", "So that", "Priority", "Status"],
           [[s.feature.key, s.key, s.title, s.as_a, s.i_want, s.so_that, s.priority, s.status] for s in data.stories])
    _sheet(wb, "Acceptance criteria", ["Story", "Kind", "Criterion", "Source agent"],
           [[s.key, c.kind, c.text, c.source_agent] for s in data.stories for c in s.criteria])
    _sheet(wb, "UX specs", ["Story", "User flow", "Screens", "States", "Accessibility", "Microcopy", "Usability risks"],
           [[s.key, [f"{i}. {x}" for i, x in enumerate(s.ux_spec.user_flow, 1)],
             [f"{x['name']}: {x['purpose']}" for x in s.ux_spec.screens],
             [f"{x['state']}: {x['behavior']}" for x in s.ux_spec.states], s.ux_spec.accessibility,
             [f"{x['element']}: {x['text']}" for x in s.ux_spec.microcopy], s.ux_spec.usability_risks]
            for s in data.stories if s.ux_spec])
    _sheet(wb, "Test scenarios", ["Story", "Title", "Type", "Steps", "Expected result"],
           [[s.key, t.title, t.type, [f"{i}. {x}" for i, x in enumerate(t.steps, 1)], t.expected_result]
            for s in data.stories for t in s.test_scenarios])
    _sheet(wb, "Tasks", ["Task", "Story", "Title", "Type", "Points", "Depends on", "Acceptance criteria", "Status"],
           [[t.key, t.story.key, t.title, t.type, t.estimate_points, ", ".join(data.deps.get(t.key, [])),
             t.acceptance_criteria, t.status] for t in data.tasks])
    _sheet(wb, "API endpoints", ["Method", "Path", "Purpose", "Stories"],
           [[e["method"], e["path"], e["purpose"], ", ".join(data.key(r) for r in e["story_refs"])]
            for e in data.outputs["solution_architect"]["api_endpoints"]])
    trace = traceability(db, data.requirement.project_id)
    _sheet(wb, "Traceability", ["Requirement", "Feature", "Story", "Criteria", "UX criteria", "UX spec", "Tests", "Tasks"],
           [[r["requirement"], r["feature"], r["story"], r["criteria"], r["ux_criteria"],
             "yes" if r["has_ux_spec"] else "NO", r["test_scenarios"], ", ".join(r["tasks"])]
            for r in trace["rows"] if r["requirement"] == data.requirement.key])
    _sheet(wb, "Concepts", ["Concept", "Definition", "Linked items"],
           [[c.name, c.definition, ", ".join(sorted(set(data.concept_links.get(c.name, []))))] for c in data.concepts])
    ba = data.outputs["business_analyst"]
    _sheet(wb, "Open questions", ["Source", "Question"],
           [["Product Owner", question_text(q)] for q in po["open_questions"]] + [["Business Analyst", g["question_for_owner"]]
                                                                    for g in ba["gaps"]])
    from app.i18n import localize_workbook
    localize_workbook(wb, data.requirement.project.language)
    name = f"{data.requirement.key}-analysis.xlsx"
    wb.save(out / name)
    return [name]


# --- Mermaid ---------------------------------------------------------------------------------

def _label(text: str) -> str:
    return '"' + text.replace('"', "#quot;").replace("\n", " ")[:120] + '"'


def _node_id(key: str) -> str:
    return re.sub(r"\W", "_", key)


def _mermaid_md(title: str, intro: str, diagrams: list[tuple[str, str]]) -> str:
    parts = [f"# {title}", "", intro, ""]
    for heading, source in diagrams:
        parts += [f"## {heading}", "", "```mermaid", source, "```", ""]
    return "\n".join(parts)


def diagrams(data: AnalysisData, out: Path, db: Session) -> list[str]:
    arch = data.outputs["solution_architect"]
    backlog = ["flowchart LR", f"  {_node_id(data.requirement.key)}[{_label(data.requirement.key + ': ' + data.requirement.title)}]"]
    for f in data.features:
        backlog.append(f"  {_node_id(f.key)}[{_label(f.key + ': ' + f.title)}]")
        backlog.append(f"  {_node_id(data.requirement.key)} --> {_node_id(f.key)}")
        for s in f.stories:
            backlog += [f"  {_node_id(s.key)}([{_label(s.key + ': ' + s.title)}])", f"  {_node_id(f.key)} --> {_node_id(s.key)}"]
            for t in s.tasks:
                backlog += [f"  {_node_id(t.key)}[/{_label(t.key + ' ' + t.type)}/]", f"  {_node_id(s.key)} --> {_node_id(t.key)}"]

    deps = ["flowchart LR"]
    for t in data.tasks:
        deps.append(f"  {_node_id(t.key)}[{_label(f'{t.key} {t.title} ({t.estimate_points} pts)')}]:::{t.type}")
    for task_key, blockers in data.deps.items():
        deps += [f"  {_node_id(b)} --> {_node_id(task_key)}" for b in blockers]
    deps += ["  classDef backend fill:#dbeafe,stroke:#1d4ed8", "  classDef frontend fill:#dcfce7,stroke:#15803d",
             "  classDef ux fill:#fae8ff,stroke:#a21caf", "  classDef testing fill:#fef3c7,stroke:#b45309",
             "  classDef devops fill:#e5e7eb,stroke:#374151"]

    components = ["flowchart TB"]
    for kind in sorted({c["kind"] for c in arch["components"]}):
        components.append(f"  subgraph {kind}[{_label(kind.capitalize())}]")
        components += [f"    {_node_id('C_' + c['name'])}[{_label(c['name'] + ': ' + c['responsibility'])}]"
                       for c in arch["components"] if c["kind"] == kind]
        components.append("  end")
    if arch["api_endpoints"]:
        components.append(f"  API{{{{{_label('API: ' + str(len(arch['api_endpoints'])) + ' endpoints')}}}}}")
        for c in arch["components"]:
            if c["kind"] in ("frontend", "integration"):
                components.append(f"  {_node_id('C_' + c['name'])} --> API")
            if c["kind"] == "backend":
                components.append(f"  API --> {_node_id('C_' + c['name'])}")

    er = ["erDiagram"]
    for entity in arch["data_entities"]:
        er.append(f"  {_node_id(entity['name'])} {{")
        er += [f"    string {_node_id(field_name.split(':')[0].strip())}" for field_name in entity["fields"] if field_name.strip()]
        er.append("  }")

    concept_map = ["flowchart LR"]
    for c in data.concepts:
        concept_map.append(f"  {_node_id('K_' + c.name)}(({_label(c.name)}))")
        for item in sorted(set(data.concept_links.get(c.name, []))):
            concept_map.append(f"  {_node_id('K_' + c.name)} --- {_node_id(item)}[{_label(item)}]")

    sources = {"backlog-map.mmd": backlog, "task-dependencies.mmd": deps, "components.mmd": components,
               "data-model.mmd": er, "concept-map.mmd": concept_map}
    for name, lines in sources.items():
        (out / name).write_text("\n".join(lines) + "\n")
    from app.i18n import localize_markdown
    (out / "diagrams.md").write_text(localize_markdown(_mermaid_md(
        f"Diagrams — {data.requirement.key}: {data.requirement.title}",
        "Mermaid diagrams generated from the approved analysis. They render on GitHub, GitLab, and in most Markdown "
        "viewers; the `.mmd` files open in mermaid.live or draw.io.",
        [("Backlog map", "\n".join(backlog)), ("Task dependencies (arrow = must finish first)", "\n".join(deps)),
         ("Components", "\n".join(components)), ("Data model", "\n".join(er)), ("Concept map", "\n".join(concept_map))]), data.requirement.project.language))
    return ["diagrams.md", *sources]


def screen_flows(data: AnalysisData, out: Path, db: Session) -> list[str]:
    parts = [f"# Screen flows — {data.requirement.key}: {data.requirement.title}", ""]
    combined = ["flowchart TD"]
    for s in data.stories:
        ux = s.ux_spec
        if ux is None:
            continue
        flow = ["flowchart TD"]
        steps = [f"{_node_id(s.key)}_{i}" for i in range(len(ux.user_flow))]
        flow += [f"  {node}[{_label(step)}]" for node, step in zip(steps, ux.user_flow)]
        flow += [f"  {a} --> {b}" for a, b in zip(steps, steps[1:])]
        for state in ux.states:
            if state["state"] in ("error", "offline", "permission_denied") and steps:
                node = f"{_node_id(s.key)}_{state['state']}"
                flow += [f"  {node}>{_label(state['state'] + ': ' + state['behavior'])}]", f"  {steps[-1]} -.-> {node}"]
        combined.append(f"  subgraph {_node_id(s.key)}_g[{_label(s.key + ': ' + s.title)}]")
        combined += ["  " + line for line in flow[1:]]
        combined.append("  end")
        parts += [f"## {s.key} · {s.title}", f"As {s.as_a}, I want {s.i_want}.", "", "```mermaid", "\n".join(flow), "```", "",
                  "| Screen | Purpose | Key elements |", "|---|---|---|"]
        parts += [f"| {x['name']} | {x['purpose']} | {', '.join(x['key_elements'])} |" for x in ux.screens]
        parts += ["", "| State | Behaviour |", "|---|---|"] + [f"| {x['state']} | {x['behavior']} |" for x in ux.states]
        parts += ["", "| Element | Text |", "|---|---|"] + [f"| {x['element']} | {x['text']} |" for x in ux.microcopy]
        parts += ["", "**Accessibility**", *[f"- {a}" for a in ux.accessibility], ""]
    from app.i18n import localize_markdown
    (out / "screen-flows.md").write_text(localize_markdown("\n".join(parts), data.requirement.project.language))
    (out / "screen-flows.mmd").write_text("\n".join(combined) + "\n")
    return ["screen-flows.md", "screen-flows.mmd"]


# --- Postman -----------------------------------------------------------------------------------

def _example(schema: dict, spec: dict, depth: int = 0):
    if depth > 6 or not isinstance(schema, dict):
        return None
    if "$ref" in schema:
        target = spec
        for part in schema["$ref"].lstrip("#/").split("/"):
            target = target.get(part, {})
        return _example(target, spec, depth + 1)
    if "example" in schema:
        return schema["example"]
    if schema.get("examples"):
        return schema["examples"][0]
    for combiner in ("allOf", "oneOf", "anyOf"):
        if schema.get(combiner):
            if combiner == "allOf":
                merged = {}
                for part in schema["allOf"]:
                    value = _example(part, spec, depth + 1)
                    if isinstance(value, dict):
                        merged.update(value)
                return merged
            return _example(schema[combiner][0], spec, depth + 1)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    if kind == "object" or "properties" in schema:
        return {k: _example(v, spec, depth + 1) for k, v in schema.get("properties", {}).items()}
    if kind == "array":
        return [_example(schema.get("items", {}), spec, depth + 1)]
    if "enum" in schema:
        return schema["enum"][0]
    return {"integer": 0, "number": 0, "boolean": False, "string": "string"}.get(kind)


def postman_collection(spec: dict, title: str) -> dict:
    base_url = (spec.get("servers") or [{"url": "http://localhost:8000"}])[0]["url"]
    schemes = spec.get("components", {}).get("securitySchemes", {})
    bearer = any(s.get("type") == "http" and s.get("scheme") == "bearer" for s in schemes.values())
    folders: dict[str, list] = {}
    for path, operations in spec.get("paths", {}).items():
        for method, op in operations.items():
            if method not in ("get", "post", "put", "patch", "delete") or not isinstance(op, dict):
                continue
            postman_path = re.sub(r"\{(\w+)\}", r":\1", path)
            params = [p for p in op.get("parameters", []) if isinstance(p, dict)]
            request = {
                "method": method.upper(),
                "header": [{"key": "Accept", "value": "application/json"}],
                "url": {"raw": "{{baseUrl}}" + postman_path, "host": ["{{baseUrl}}"],
                        "path": [seg for seg in postman_path.split("/") if seg],
                        "variable": [{"key": p["name"], "value": str(_example(p.get("schema", {}), spec) or ""),
                                      "description": p.get("description", "")}
                                     for p in params if p.get("in") == "path"],
                        "query": [{"key": p["name"], "value": str(_example(p.get("schema", {}), spec) or ""),
                                   "disabled": not p.get("required", False)}
                                  for p in params if p.get("in") == "query"]},
                "description": op.get("description") or op.get("summary", ""),
            }
            body_schema = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            if body_schema:
                request["header"].append({"key": "Content-Type", "value": "application/json"})
                request["body"] = {"mode": "raw", "raw": json.dumps(_example(body_schema, spec), indent=2),
                                   "options": {"raw": {"language": "json"}}}
            stories = op.get("x-stories", [])
            item = {"name": op.get("summary") or op.get("operationId") or f"{method.upper()} {path}",
                    "request": request,
                    "event": [{"listen": "test", "script": {"type": "text/javascript", "exec": [
                        "pm.test('Status is 2xx', function () { pm.expect(pm.response.code).to.be.within(200, 299); });"]}}]}
            if stories:
                item["request"]["description"] += f"\n\nStories: {', '.join(stories)}"
            folders.setdefault((op.get("tags") or ["General"])[0], []).append(item)
    collection = {
        "info": {"name": title, "description": spec.get("info", {}).get("description", ""),
                 "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
        "item": [{"name": name, "item": items} for name, items in folders.items()],
        "variable": [{"key": "baseUrl", "value": base_url}],
    }
    if bearer:
        collection["auth"] = {"type": "bearer", "bearer": [{"key": "token", "value": "{{token}}", "type": "string"}]}
        collection["variable"].append({"key": "token", "value": ""})
    return collection


def swagger_html(spec: dict, title: str) -> str:
    embedded = json.dumps(spec).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{title}</title>
<link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css"></head>
<body><div id="swagger"></div>
<script src="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
<script>SwaggerUIBundle({{spec: {embedded}, dom_id: "#swagger"}});</script>
</body></html>
"""
