"""Simulated agents: plausible, consistent answers built from the requirement text, no model call.

Used to try the whole workflow (analysis, approval, deliverables, skill improvement) before
real models are connected. Every agent reads the same context a real model would (the
requirement and the earlier agents' JSON outputs), so cross-references stay consistent and
pass the same validation. Outputs are clearly marked as simulated.
"""
import json
import re
import time

from app.agents import schemas
from app.agents.deliverable_specs import IntegrationGuideOutput, OpenApiOutput, PrototypeOutput
from app.agents.inception_specs import IdeaAnalysisOutput, JourneyOutput, MarketResearchOutput, ProductStrategyOutput
from app.core.config import settings
from app.llm import simulation_ar as ar
from app.llm.base import LLMError, LLMOutputInvalid, LLMResult, T

STOPWORDS = set("""a an the and or of to in on for with without from by as at is are be can should must will would
when while if then than that this these those it its their there they them we our you your i my me he she his her
during after before into about over under between up down out more most less least all any each every some such only
also not no yes do does did done has have had been being was were which who whom what where why how want wants need needs
able allow allows let lets so very just same other new last next first one two""".split())
# Action verbs are not domain concepts.
VERBS = set("""upload uploads download submit submits review reviews approve approves reject rejects create creates update
updates delete deletes view views browse browses manage manages send sends receive receives enroll enrolls select add
remove edit open close check use get set show shows count counts reduce reduces track tracks notify notifies continue
loses lose return returns take takes make makes list lists""".split())
ROLES = ["learner", "student", "teacher", "instructor", "admin", "administrator", "manager", "customer", "employee",
         "partner", "supervisor", "user", "visitor", "member", "agent", "operator", "reviewer", "trainer"]


def _section(text: str, title: str) -> str:
    match = re.search(rf"^# {re.escape(title)}.*?\n(.*?)(?=^# |\Z)", text, re.S | re.M)
    return match.group(1).strip() if match else ""


def _json_block(text: str, agent_title: str) -> dict:
    match = re.search(rf"^# Output of the {re.escape(agent_title)}\n```json\n(.*?)\n```", text, re.S | re.M)
    return json.loads(match.group(1)) if match else {}


def _requirement(text: str) -> tuple[str, str, str]:
    match = re.search(r"^# Requirement (R-\d+): (.+?)\n\n(.*?)(?=\n\n# |\n\nPriority given|\Z)", text, re.S | re.M)
    if match:
        return match.group(1), match.group(2).strip(), match.group(3).strip()
    match = re.search(r"# (?:Analysis report|تقرير التحليل) — (R-\d+): (.+)", text)
    return (match.group(1), match.group(2).strip(), "") if match else ("R-?", "the requirement", "")


def _keywords(text: str, limit: int = 3) -> list[str]:
    words = [_singular(w) for w in re.findall(r"[A-Za-z][A-Za-z-]{3,}", text.lower())
             if w not in STOPWORDS and w not in VERBS and _singular(w) not in ROLES]
    seen: list[str] = []
    for word in sorted(words, key=lambda w: (-words.count(w), words.index(w))):
        if word not in seen:
            seen.append(word)
    return seen[:limit]


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") and len(word) > 3 else word


def _role(text: str) -> str:
    lowered = text.lower()
    return next((r for r in ROLES if re.search(rf"\b{r}s?\b", lowered)), "user")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "items"


def _story_refs(po: dict) -> list[str]:
    return [s["ref"] for f in po.get("features", []) for s in f["stories"]]


class SimulationProvider:
    """Pretends to be `model` (e.g. claude-opus-5-5) so runs show which model would be used."""
    name = "simulation"

    def __init__(self, model: str | None = None, effort: str | None = None):
        self.model = model or settings.llm_cloud_model or "claude-opus-5-5"
        self.effort = effort or settings.llm_cloud_effort  # what the real provider would use

    def generate(self, *, system: str, user: str, output_type: type[T], images: list[dict] | None = None,
                 web_search: bool = False) -> LLMResult:
        if settings.simulation_delay_seconds:
            time.sleep(settings.simulation_delay_seconds)
        builder = BUILDERS.get(output_type.__name__)
        if builder is None:
            raise NotImplementedError(f"No simulation for {output_type.__name__}")
        from app.services.platform_settings import roll
        if "# Your previous answer had problems" not in user and roll("invalid_output"):
            raise LLMOutputInvalid(f"[Simulated scenario] The answer did not match {output_type.__name__}",
                                   '{"simulated": "invalid output"}', (len(system) + len(user)) // 4, 8)
        if roll("refusal"):
            raise LLMError("[Simulated scenario] The model declined this request (refusal)")
        data = builder(user)
        output = output_type.model_validate(data)
        raw = output.model_dump_json()
        return LLMResult(output=output, provider=self.name, model=self.model, raw_text=raw,
                         input_tokens=(len(system) + len(user)) // 4, output_tokens=len(raw) // 4)


# --- analysis agents -----------------------------------------------------------------------

def _product_owner(ctx: str) -> dict:
    key, title, description = _requirement(ctx)
    if ar.is_arabic(ctx):
        return ar.product_owner(key, title, description, _section(ctx, "Feedback from the project owner"))
    role = _role(f"{title} {description}")
    words = _keywords(f"{title} {title} {description}")
    main = words[0] if words else "item"
    feedback = _section(ctx, "Feedback from the project owner")
    stories = [
        {"ref": "S1", "title": f"{title}", "as_a": role, "i_want": f"to {title[0].lower() + title[1:]}",
         "so_that": "I can complete my goal without help", "priority": "must",
         "acceptance_criteria": [f"Given I am a signed-in {role}, when I {title[0].lower() + title[1:]}, then the result is saved and confirmed",
                                 f"Given invalid input, when I submit, then I see what to correct"]},
        {"ref": "S2", "title": f"Recover when {main} actions fail", "as_a": role,
         "i_want": f"clear feedback and recovery when something goes wrong with the {main}",
         "so_that": "I never lose work or get stuck", "priority": "should",
         "acceptance_criteria": [f"Given a failure while working with the {main}, when it happens, then my progress is kept and I can retry"]},
    ]
    if len(description) > 160:
        stories.append({"ref": "S3", "title": f"Review {main} history", "as_a": role,
                        "i_want": f"to see the history of my {main} activity", "so_that": "I can verify what happened",
                        "priority": "could", "acceptance_criteria": [f"Given past activity, when I open the history, then entries are listed newest first"]})
    return {
        "summary": f"[Simulated analysis] {title}. {description[:300]}",
        "goals": [f"Let a {role} {title[0].lower() + title[1:]} reliably", "Reduce support requests"]
                 + ([f"Address owner feedback: {feedback[:200]}"] if feedback else []),
        "features": [{"ref": "F1", "title": title, "description": description or title,
                      "business_value": f"Improves the {role} experience around the {main}", "priority": "must",
                      "stories": stories}],
        "concepts": [{"name": _singular(w).capitalize(), "definition": f"Domain term from {key}: the {_singular(w)} the {role} works with"}
                     for w in words[:2]] + [{"name": role.capitalize(), "definition": f"Person who uses this feature ({role})"}],
        "open_questions": _requirement_questions(key, title, description, main, role),
    }


def _requirement_questions(key: str, title: str, description: str, main: str, role: str) -> list[str]:
    """Simulated questions about this requirement only: its key, its title and its own words."""
    items = [f"[Simulated] {key} '{title}': which limits apply to the {main} here (size, count, time)?",
             f"[Simulated] {key} '{title}': who besides the {role} must be notified when it is done?"]
    first = re.split(r"[.,;\n]", description.strip(), maxsplit=1)[0].strip()[:80]
    if len(first) > 12 and first != title:
        items.append(f"[Simulated] {key}: what exactly does '{first}' mean, and when is it done?")
    return items


def _business_analyst(ctx: str) -> dict:
    po = _json_block(ctx, "Product Owner")
    refs = _story_refs(po)
    main = (_keywords(_requirement(ctx)[1]) or ["item"])[0]
    others = re.findall(r"^- (R-\d+): (.+?) —", _section(ctx, "Other requirements in this project"), re.M)
    words = set(_keywords(" ".join(f"{s['title']} {s['i_want']}" for f in po["features"] for s in f["stories"]), 6))
    if ar.is_arabic(ctx):
        ar_words = set(ar.keywords(" ".join(f"{s['title']} {s['i_want']}" for f in po["features"] for s in f["stories"]), 6))
        return ar.business_analyst(po, refs, [{"requirement_key": k, "relation": "related_to",
                                               "rationale": "يشتركان في: " + "، ".join(sorted(ar_words & set(ar.keywords(t, 6))))}
                                              for k, t in others if ar_words & set(ar.keywords(t, 6))][:3],
                                  _requirement(ctx)[0])
    related = [{"requirement_key": k, "relation": "related_to",
                "rationale": f"Both involve the {', '.join(sorted(words & set(_keywords(t, 6))))}"}
               for k, t in others if words & set(_keywords(t, 6))]
    return {
        "business_rules": [{"ref": "BR1", "story_refs": refs[:1], "rule": f"Only the owner of {_article(main)} {main} may change it"},
                           {"ref": "BR2", "story_refs": refs[1:2] or refs[:1], "rule": "Every failure is logged with a reference the user can quote"}],
        "edge_cases": [{"story_ref": refs[0], "scenario": "The same action is submitted twice", "expected_behavior": "It is processed once"},
                       {"story_ref": refs[-1], "scenario": "The connection drops mid-action", "expected_behavior": "Progress is kept and the user can resume"}],
        "gaps": [{"description": f"Retention period for {main} data is not defined",
                  "question_for_owner": f"[Simulated] {_requirement(ctx)[0]} '{_requirement(ctx)[1]}': how long must "
                                        f"{main} records be kept?"}],
        "additional_acceptance_criteria": [{"story_ref": refs[0], "criterion": "The action completes within 2 seconds for 95% of requests"}],
        "related_requirements": related[:3],
        "concepts": [{"name": "Audit entry", "definition": "Record of who did what and when"}],
    }


def _ux_designer(ctx: str) -> dict:
    po = _json_block(ctx, "Product Owner")
    stories = [s for f in po["features"] for s in f["stories"]]
    if ar.is_arabic(ctx):
        return ar.ux_designer(stories)
    specs = []
    for story in stories:
        screen = f"{story['title']} screen"
        specs.append({
            "story_ref": story["ref"],
            "user_flow": [f"{story['as_a'].capitalize()} opens {screen}", f"Completes: {story['i_want']}", "Sees confirmation"],
            "screens": [{"name": screen, "purpose": story["i_want"], "key_elements": ["Primary action button", "Status message", "Help link"]}],
            "states": [{"state": "empty", "behavior": "Explains what to do first, with one primary action"},
                       {"state": "loading", "behavior": "Skeleton placeholders; primary action disabled"},
                       {"state": "error", "behavior": "Inline message with a retry action; entered data kept"},
                       {"state": "success", "behavior": "Confirmation message announced to screen readers"}],
            "accessibility": ["All actions reachable by keyboard with visible focus", "Status changes announced via aria-live=polite",
                              "Text contrast at least 4.5:1"],
            "microcopy": [{"element": "Primary button", "text": "Continue"},
                          {"element": "Error message", "text": "Something went wrong. Your work is saved; try again."}],
            "ux_acceptance_criteria": [f"The primary action on {screen} is visible without scrolling on a 360px-wide screen",
                                       "Every error message says what happened and what to do next"],
            "usability_risks": ["Users may not notice background saving"],
        })
    return {"personas": [{"name": f"Busy {stories[0]['as_a']}", "needs": ["Finish quickly", "Clear status at every step"]}],
            "design_principles": ["One primary action per screen", "Never lose user input"], "story_specs": specs}


def _solution_architect(ctx: str) -> dict:
    po = _json_block(ctx, "Product Owner")
    refs = _story_refs(po)
    if ar.is_arabic(ctx):
        return ar.solution_architect(refs)
    _, title, description = _requirement(ctx)
    main = (_keywords(f"{title} {description}") or ["item"])[0]
    resource = _slug(main) + "s"
    entity = main.capitalize()
    return {
        "components": [{"name": f"{entity} service", "kind": "backend", "responsibility": f"Business rules and storage for {main}s"},
                       {"name": f"{entity} UI", "kind": "frontend", "responsibility": "Screens from the UX specification"},
                       {"name": "Audit log", "kind": "data", "responsibility": "Append-only audit entries"}],
        "api_endpoints": [{"method": "POST", "path": f"/{resource}", "purpose": f"Create a {main}", "story_refs": refs[:1]},
                          {"method": "GET", "path": f"/{resource}/{{id}}", "purpose": f"Get one {main}", "story_refs": refs[:1]},
                          {"method": "POST", "path": f"/{resource}/{{id}}/retry", "purpose": "Retry a failed action",
                           "story_refs": refs[1:2] or refs[:1]}],
        "data_entities": [{"name": entity, "fields": ["id", "owner_id", "status", "created_at", "updated_at"], "story_refs": refs},
                          {"name": "AuditEntry", "fields": ["id", "actor_id", "action", "created_at"], "story_refs": refs[1:2] or refs[:1]}],
        "technical_risks": [{"risk": "Duplicate submissions", "mitigation": "Idempotency key on create and retry"}],
        "decisions": [{"decision": "REST endpoints per resource", "rationale": "Matches the existing API style"}],
    }


def _qa_tester(ctx: str) -> dict:
    po = _json_block(ctx, "Product Owner")
    if ar.is_arabic(ctx):
        return ar.qa_tester([s for f in po["features"] for s in f["stories"]])
    scenarios = []
    for f in po["features"]:
        for s in f["stories"]:
            scenarios += [
                {"story_ref": s["ref"], "title": f"{s['title']}: happy path", "type": "functional",
                 "steps": ["Sign in", f"Do: {s['i_want']}", "Observe the result"], "expected_result": s["acceptance_criteria"][0]},
                {"story_ref": s["ref"], "title": f"{s['title']}: keyboard only", "type": "accessibility",
                 "steps": ["Use only the keyboard", "Complete the flow"], "expected_result": "Every step is reachable and focus is visible"},
            ]
    scenarios.append({"story_ref": _story_refs(po)[-1], "title": "Duplicate submission", "type": "negative",
                      "steps": ["Submit the same action twice quickly"], "expected_result": "Processed once; second attempt shows a clear message"})
    return {"test_scenarios": scenarios, "coverage_notes": ["Performance criterion needs a load test environment"]}


def _scrum_master(ctx: str) -> dict:
    po = _json_block(ctx, "Product Owner")
    if ar.is_arabic(ctx):
        return ar.scrum_master([s for f in po["features"] for s in f["stories"]], po["features"][0]["title"])
    tasks, n = [], 1
    for f in po["features"]:
        for s in f["stories"]:
            backend, frontend, testing = f"T{n}", f"T{n + 1}", f"T{n + 2}"
            tasks += [
                {"ref": backend, "story_ref": s["ref"], "title": f"API for: {s['title']}", "type": "backend",
                 "description": f"Implement the endpoints and business rules for {s['ref']}",
                 "acceptance_criteria": ["Business rules enforced", "Unit tests pass"], "estimate_points": 3, "depends_on": []},
                {"ref": frontend, "story_ref": s["ref"], "title": f"Screen for: {s['title']}", "type": "frontend",
                 "description": f"Build the UX screen and states for {s['ref']}",
                 "acceptance_criteria": ["Matches the UX states and microcopy", "Meets the accessibility criteria"],
                 "estimate_points": 5, "depends_on": [backend]},
                {"ref": testing, "story_ref": s["ref"], "title": f"Tests for: {s['title']}", "type": "testing",
                 "description": f"Automate the QA scenarios of {s['ref']}", "acceptance_criteria": ["Scenarios pass in CI"],
                 "estimate_points": 2, "depends_on": [backend, frontend]},
            ]
            n += 3
    return {"tasks": tasks, "sprint_goal_suggestion": f"Deliver: {po['features'][0]['title']}",
            "delivery_risks": ["Open questions may change scope"]}


# --- deliverable agents -------------------------------------------------------------------

def _report_endpoints(ctx: str) -> list[tuple[str, str, str, list[str]]]:
    rows = re.findall(r"^\| (GET|POST|PUT|PATCH|DELETE) \| `([^`]+)` \| ([^|]*) \| ([^|]*) \|", ctx, re.M)
    return [(m, p, purpose.strip(), [s.strip() for s in stories.split(",") if s.strip()]) for m, p, purpose, stories in rows]


def _api_designer(ctx: str) -> dict:
    key, title, _ = _requirement(ctx)
    paths: dict = {}
    for method, path, purpose, stories in _report_endpoints(ctx):
        op = {"operationId": _slug(f"{method}-{path}").replace("-", "_"), "summary": purpose, "tags": [title],
              "x-stories": stories, "responses": {"200": {"description": "OK", "content": {"application/json": {
                  "schema": {"$ref": "#/components/schemas/Resource"}}}}, "401": {"description": "Not authenticated"},
                  "404": {"description": "Not found"}}}
        params = [{"name": n, "in": "path", "required": True, "schema": {"type": "string", "example": "123"}}
                  for n in re.findall(r"\{(\w+)\}", path)]
        if params:
            op["parameters"] = params
        if method in ("POST", "PUT", "PATCH"):
            op["requestBody"] = {"required": True, "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/ResourceInput"}}}}
            op["responses"]["422"] = {"description": "Validation error"}
        paths.setdefault(path, {})[method.lower()] = op
    spec = {"openapi": "3.1.0", "info": {"title": f"{key} {title} API (simulated)", "version": "0.1.0"},
            "servers": [{"url": "https://api.example.test"}], "security": [{"bearerAuth": []}], "paths": paths,
            "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}, "schemas": {
                "Resource": {"type": "object", "properties": {"id": {"type": "string", "example": "123"},
                                                              "status": {"type": "string", "example": "active"}}},
                "ResourceInput": {"type": "object", "properties": {"note": {"type": "string", "example": "Example"}}}}}}
    import yaml
    return {"openapi_yaml": yaml.safe_dump(spec, sort_keys=False), "assumptions": ["Simulated: generic schemas"]}


def _technical_writer(ctx: str) -> dict:
    key, title, _ = _requirement(ctx)
    spec_match = re.search(r"# OpenAPI specification\n```yaml\n(.*?)\n```", ctx, re.S)
    paths = []
    if spec_match:
        import yaml
        paths = [(m.upper(), p) for p, ops in (yaml.safe_load(spec_match.group(1)).get("paths") or {}).items() for m in ops]
    else:
        paths = [(m, p) for m, p, _, _ in _report_endpoints(ctx)]
    if ar.is_arabic(ctx):
        endpoints = "\n".join(f"### {m} `{p}`\nالطلب والاستجابة حسب مواصفة OpenAPI.\n" for m, p in paths)
        return {"markdown": f"# دليل التكامل — {key}: {title} (محاكاة)\n\n## نظرة عامة\n{title}.\n\n"
                            f"## المصادقة\nأرسل `Authorization: Bearer <token>`.\n\n## نقاط الـ API\n{endpoints}\n"
                            "## المسارات المعتادة\n1. الإنشاء\n2. متابعة الحالة\n3. إعادة المحاولة عند الفشل\n\n"
                            "## معالجة الأخطاء\n401 أعد المصادقة؛ 422 صحح المدخلات؛ 5xx أعد المحاولة بفواصل متزايدة.\n"}
    endpoints = "\n".join(f"### {m} `{p}`\nRequest and response follow the OpenAPI specification.\n" for m, p in paths)
    return {"markdown": f"# Integration guide — {key}: {title} (simulated)\n\n## Overview\n{title}.\n\n"
                        f"## Authentication\nSend `Authorization: Bearer <token>`.\n\n## Endpoints\n{endpoints}\n"
                        "## Typical flows\n1. Create\n2. Check status\n3. Retry on failure\n\n"
                        "## Error handling\n401 re-authenticate; 422 fix input; 5xx retry with backoff.\n"}


def _ui_prototyper(ctx: str) -> dict:
    # In the analysis report, "- **Name**: purpose" bullets are exactly the UX screens.
    screens = list(dict.fromkeys(re.findall(r"^- \*\*(.+?)\*\*: ", ctx, re.M))) or ["Main screen"]
    sections = "\n".join(
        f'<section class="screen" id="s{i}" aria-labelledby="h{i}"><h2 id="h{i}">{s}</h2>'
        f'<p class="state" aria-live="polite">success</p><button type="button">Continue</button></section>'
        for i, s in enumerate(screens))
    return {"files": [
        {"path": "index.html", "content": (f'<!doctype html><html lang="ar" dir="rtl"><head>' if ar.is_arabic(ctx) else f'<!doctype html><html lang="en"><head>') + f'<meta charset="utf-8"><title>Prototype</title>'
                                          f'<link rel="stylesheet" href="styles.css"></head><body><header><label>State '
                                          f'<select id="state"><option>success</option><option>empty</option><option>loading</option>'
                                          f'<option>error</option></select></label></header><main>{sections}</main>'
                                          f'<script src="app.js"></script></body></html>'},
        {"path": "styles.css", "content": "body{font-family:system-ui;margin:2rem}button:focus-visible{outline:3px solid #1d4ed8}"
                                          ".screen{border:1px solid #ccc;border-radius:8px;padding:1rem;margin:1rem 0}"},
        {"path": "app.js", "content": "document.getElementById('state').addEventListener('change', e => "
                                      "document.querySelectorAll('.state').forEach(n => { n.textContent = e.target.value; }));"},
    ], "screens": screens, "notes": ["Simulated prototype: one section per screen with a state switcher"]}


# --- idea analysis (inception) ------------------------------------------------------------------

def _project(ctx: str) -> dict:
    name = (re.search(r"^# Project: (.+)$", ctx, re.M) or [None, "the project"])[1]
    brief = _section(ctx, "Brief")

    def field(label: str) -> str:
        match = re.search(rf"^{label}: (.*)$", brief, re.M)
        value = match.group(1).strip() if match else ""
        return "" if value == "(not provided)" else value

    def items(label: str) -> list[str]:
        match = re.search(rf"^{label}:\n((?:- .*\n?)+)", brief, re.M)
        return [line[2:].strip() for line in match.group(1).splitlines()] if match else []

    links = re.findall(r"^- \[(\w+)\] (\S+) — ([^:]*):", _section(ctx, "Links provided by the owner"), re.M)
    images = [l for l in _section(ctx, "Images attached").splitlines() if l.startswith("- ")]
    internal = re.findall(r"^- (.+?) \(similarity ([\d.]+); shared: ([^)]*)\): (.*)$",
                          _section(ctx, "Possibly similar projects on this platform"), re.M)
    return {"name": name, "idea": _section(ctx, "Idea"), "problem": field("Problem"), "users": field("Target users"),
            "constraints": field("Constraints"), "goals": items("Goals"), "examples": items("Examples"),
            "metrics": items("Success metrics"), "must": items("Main requirements") + items("Features") + items("Pages") + items("Screens"), "links": links, "images": images, "internal": internal,
            "additions": re.findall(r"^- \[(\w+)\] ([^:\n]+): (.*)$",
                                    _section(ctx, "Features and requirements the owner added"), re.M)}


def _owner_answers(ctx: str) -> list[tuple[str, str]]:
    section = _section(ctx, "Owner answers to earlier questions")
    return [(q.strip(), a.strip()) for q, a in re.findall(r"^## Q: ([^\n]+)\n(.*?)(?=^## Q: |\Z)", section, re.S | re.M)]


def _idea_analyst(ctx: str) -> dict:
    out = _idea_analyst_base(ctx)
    answered = {q for q, _ in _owner_answers(ctx)}
    out["questions"] = [_with_options(q, arabic=ar.is_arabic(ctx)) for q in out["questions"] if q not in answered]
    return out


def _with_options(question: str, arabic: bool) -> dict:
    """Simulated suggestions: a yes/no pick, or a few typical scopes the owner can combine."""
    if arabic:
        options, multiple = (["نعم", "لا", "لاحقاً"], False) if question.startswith(("هل", "أ")) else \
            (["في النسخة الأولى", "في نسخة لاحقة", "غير مطلوب"], False)
    elif question.lower().startswith(("can ", "do ", "does ", "is ", "should ", "will ")):
        options, multiple = ["Yes", "No", "Later"], False
    elif question.lower().startswith("who"):
        options, multiple = ["The project owner", "The end users", "A manager or sponsor"], True
    else:
        options, multiple = ["In the first version", "In a later version", "Not needed"], False
    return {"question": question, "suggested_answers": options, "multiple": multiple}


def _without_answered(ctx: str, out: dict) -> dict:
    answered = {q for q, _ in _owner_answers(ctx)}
    out["open_questions"] = [_with_options(q, arabic=ar.is_arabic(ctx)) for q in out["open_questions"] if q not in answered]
    return out


def _refined_brief(p: dict, idea: dict, strategy: dict, answers: list[tuple[str, str]], arabic: bool) -> dict:
    decided = "\n".join(f"{q} → {a}" for q, a in answers)
    prefix = "[محاكاة] قرارات المالك: " if arabic else "[Simulated] Owner decisions: "
    return {"description": p["idea"] or idea.get("summary", ""),
            "problem": p["problem"] or idea.get("problem_statement", ""),
            "target_users": p["users"] or ", ".join(idea.get("target_segments", [])),
            "goals": p["goals"] or [f["title"] for f in strategy["initial_features"][:4]],
            "constraints": p["constraints"] or ("; ".join(a for _, a in answers[:3]) if answers else ""),
            "success_metrics": p["metrics"] or strategy["success_metrics"],
            "notes": f"{prefix}\n{decided}" if answers else ""}


def _idea_analyst_base(ctx: str) -> dict:
    p = _project(ctx)
    filled = sum(bool(x) for x in (p["problem"], p["users"], p["goals"], p["examples"], p["constraints"], p["metrics"],
                                   p["links"], p["images"]))
    gaps = [label for label, value in (("Problem statement", p["problem"]), ("Target users", p["users"]),
                                       ("Goals", p["goals"]), ("Usage examples", p["examples"]),
                                       ("Constraints", p["constraints"]), ("Success metrics", p["metrics"]),
                                       ("Benchmark links", p["links"]), ("Images or mockups", p["images"])) if not value]
    if ar.is_arabic(ctx):
        return ar.idea_analyst(p, filled, gaps)
    main = (_keywords(f"{p['name']} {p['idea']} {p['problem']}") or ["product"])[0]
    users = [u.strip() for u in re.split(r"[,;]", p["users"]) if u.strip()] or ["Primary users (not specified)"]
    return {
        "summary": f"[Simulated idea analysis] {p['name']}: {p['idea'][:400]}",
        "problem_statement": p["problem"] or f"Not stated in the brief; inferred: people need a better way to handle {main}.",
        "value_proposition": f"Make {main} work simpler and more reliable for {users[0]}.",
        "target_segments": users[:4],
        "clarity_score": max(1, min(5, 1 + filled // 2)),
        "clarity_gaps": [f"{g} not provided" for g in gaps],
        "assumptions": [{"assumption": f"{users[0]} feel the {main} problem often enough to change their habits",
                         "risk": "high", "how_to_validate": "Interview 5 target users before building"},
                        {"assumption": "An MVP can be delivered within the stated constraints", "risk": "medium",
                         "how_to_validate": "Estimate the MVP after the first requirement analyses"}],
        "risks": [{"risk": "Low adoption", "likelihood": "medium", "mitigation": "Pilot with one team first"},
                  {"risk": "Scope creep", "likelihood": "high", "mitigation": "Freeze the MVP scope at approval"}],
        "questions": [f"Who decides whether {p['name']} is successful?"]
                     + [f"Can you add: {g.lower()}?" for g in gaps[:3]],
    }


def _market_researcher(ctx: str) -> dict:
    p = _project(ctx)
    if ar.is_arabic(ctx):
        return ar.market_researcher(p)
    similar = [{"name": title.strip() or url, "url": url, "kind": "benchmark_provided",
                "similarities": [f"Covers the same need as {p['name']}"], "differences": ["To be confirmed by a real review"],
                "lessons": [f"Review its onboarding and pricing ({kind})"]} for kind, url, title in p["links"]]
    similar += [{"name": name, "url": "", "kind": "internal_project",
                 "similarities": [f"Shares: {shared}"], "differences": ["Different project on this platform"],
                 "lessons": ["Reuse its analysis, skills and components where they fit"]}
                for name, score, shared, _ in p["internal"]]
    duplicate = any(float(score) >= 0.5 for _, score, _, _ in p["internal"])
    competitors = sum(1 for kind, _, _ in p["links"] if kind == "competitor")
    originality = "duplicate" if duplicate else "crowded" if competitors >= 3 else "differentiated" if similar else "novel"
    return {
        "similar_ideas": similar,
        "benchmark_reviews": [{"url": url, "takeaway": f"[Simulated] Compare its main flow with {p['name']}'s MVP"}
                              for _, url, _ in p["links"]],
        "market_gaps": ["[Simulated] No market search was performed; run with a real model to find gaps"],
        "differentiators": [f"Built around {p['users'] or 'the target users'}' own workflow",
                            "Traceable requirements and UX from day one"],
        "originality": originality,
        "originality_rationale": f"[Simulated] Based only on the {len(p['links'])} link(s) you provided and "
                                 f"{len(p['internal'])} similar project(s) on this platform; no external search.",
    }


def _product_strategist(ctx: str) -> dict:
    p = _project(ctx)
    idea = _json_block(ctx, "Idea Analyst")
    market = _json_block(ctx, "Market Researcher")
    arabic = ar.is_arabic(ctx)
    out = ar.product_strategist(p, idea, market) if arabic else _product_strategist_en(p, idea, market)
    titles = {f["title"].lower() for f in out["initial_features"]}
    for priority, title, description in p["additions"]:
        if title.strip().lower() not in titles:
            out["initial_features"].append({"title": title.strip(), "description": description.strip(),
                                            "priority": "must" if priority in ("high", "critical") else "should",
                                            "rationale": "أضافها المالك" if arabic else "Added by the owner"})
    out["refined_brief"] = _refined_brief(p, idea, out, _owner_answers(ctx), arabic)
    out["technology"] = _technology(ctx, arabic)
    return out


def _environment_engineer(ctx: str) -> dict:
    """[Simulated] A stack profile that works on this machine: a Python environment with a hello world and its test."""
    asked = (ctx.split("# Technology asked for", 1)[-1].strip().splitlines() or ["stack"])[0][:80]
    return {"key": "", "label": f"{asked} (simulated)", "product": "app",
            "summary": f"[Simulated] An environment for: {asked}.", "deliverable": "other",
            "rules": [f"[Simulated] Write the code for {asked} in app/, tests in tests/ with unittest."],
            "dockerfile": "FROM python:3.12-slim\nRUN useradd --uid 10001 --create-home sandbox\nUSER 10001\n",
            "writable": False, "memory_mb": 1024, "install_command": [],
            "test_command": ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
            "create_commands": [],
            "hello_files": [{"path": "app/__init__.py", "content": ""},
                            {"path": "app/main.py", "content": "NAME = '{{name}}'\nIDEA = '{{idea}}'\n"},
                            {"path": "tests/__init__.py", "content": ""},
                            {"path": "tests/test_hello.py", "content": "import unittest\nfrom app.main import NAME\n\n"
                             "class T(unittest.TestCase):\n    def test_name(self):\n        self.assertTrue(NAME)\n"}],
            "started_marker": "app/main.py", "build": None,
            "run": {"run": "python -m app.main", "test": "python -m unittest"},
            "limits": "[Simulated] Nothing is really built for this technology in simulation."}


def _technology(ctx: str, arabic: bool) -> dict:
    """[Simulated] The technology from the words of the idea (a fixed one is kept)."""
    from app.services.stacks import _KEYWORDS, catalog
    PRESETS = catalog()
    fixed = re.search(r"^## (.+?) for ", ctx.split("# Technology", 1)[1], re.M) if "# Technology (fixed" in ctx else None
    if fixed:
        key = next((k for k, v in PRESETS.items() if v["label"] == fixed.group(1)), None)
        if key:
            return {"preset": key, "description": fixed.group(1), "reason": "[Simulated] The project's technology is already fixed."}
    text = ctx.split("# Brief", 1)[0].lower() + " " + ctx.lower()[:20000]
    scores = {k: [w for w in words if w in text] for k, words in _KEYWORDS.items()}
    best = max(scores, key=lambda k: (len(scores[k]), k == "web"))
    words = ", ".join(scores[best][:4]) or ("لا شيء محدد" if arabic else "nothing specific")
    key = best if scores[best] else "web"
    return {"preset": key, "description": PRESETS.get(key, {}).get("label", key),
            "reason": (f"[محاكاة] تذكر الفكرة: {words}." if arabic else f"[Simulated] The idea mentions: {words}.")}


def _experience_designer(ctx: str) -> dict:
    """Simulated journey: entry points, a welcome and home screen, one screen and one flow per proposed feature."""
    p = _project(ctx)
    arabic = ar.is_arabic(ctx)
    strategy = _json_block(ctx, "Product Strategist")
    features = strategy.get("initial_features", [])[:5]
    personas = [x["name"] for x in strategy.get("personas", [])] or (["المستخدم"] if arabic else ["User"])
    t = (lambda a, e: a) if arabic else (lambda a, e: e)
    screens = [{"ref": "SC1", "name": t("الترحيب", "Welcome"), "purpose": t(f"تعريف سريع بـ{p['name']}", f"Introduce {p['name']}"),
                "key_elements": [t("ما يقدمه التطبيق", "What the app does"), t("ابدأ", "Get started")], "first_run": True},
               {"ref": "SC2", "name": t("الحساب والأذونات", "Account and permissions"),
                "purpose": t("إنشاء حساب ومنح الأذونات اللازمة", "Create an account and grant what the app needs"),
                "key_elements": [t("تسجيل", "Sign up"), t("الأذونات", "Permissions")], "first_run": True},
               {"ref": "SC3", "name": t("الرئيسية", "Home"), "purpose": t("الوصول إلى المهام الرئيسية", "Reach the main tasks"),
                "key_elements": [f["title"] for f in features] or [t("المهمة الرئيسية", "Main task")], "first_run": False}]
    flows = []
    for i, f in enumerate(features, 4):
        screens.append({"ref": f"SC{i}", "name": f["title"][:60], "purpose": f["description"][:200],
                        "key_elements": [t("المحتوى الرئيسي", "Main content"), t("الإجراء الرئيسي", "Primary action")],
                        "first_run": False})
        flows.append({"name": f["title"][:80], "persona": personas[0], "goal": f["title"][:120],
                      "steps": [{"screen_ref": "SC3", "action": t(f"يختار {f['title'][:40]}", f"Chooses {f['title'][:40]}"),
                                 "result": t("تفتح الشاشة", "The screen opens")},
                                {"screen_ref": f"SC{i}", "action": t("ينفذ المهمة", "Completes the task"),
                                 "result": t("يرى النتيجة ويعود إلى الرئيسية", "Sees the result and returns home")}]})
    if not flows:
        flows.append({"name": t("الاستخدام الأول", "First use"), "persona": personas[0], "goal": t("البدء", "Get started"),
                      "steps": [{"screen_ref": "SC1", "action": t("يضغط ابدأ", "Taps Get started"), "result": "SC2"},
                                {"screen_ref": "SC2", "action": t("ينشئ حساباً", "Creates an account"), "result": "SC3"}]})
    prefix = "[محاكاة] " if arabic else "[Simulated] "
    return {
        "entry_points": [{"name": t("صفحة المتجر", "Store listing"), "who": personas[0], "lands_on": "SC1"},
                         {"name": t("رابط مشاركة", "Shared link"), "who": personas[-1], "lands_on": "SC3"}],
        "screens": screens, "flows": flows,
        "first_run_experience": [prefix + t("شاشة الترحيب", "Welcome screen"), t("إنشاء الحساب ومنح الأذونات", "Account and permissions"),
                                 t("الانتقال إلى الرئيسية", "Land on Home")],
        "navigation": prefix + t("شريط سفلي: الرئيسية، السجل، الإعدادات", "Bottom tabs: Home, History, Settings"),
        "open_ux_questions": [t("هل يلزم تسجيل الدخول قبل أول استخدام؟", "Is an account required before the first use?")],
    }


def _product_strategist_en(p: dict, idea: dict, market: dict) -> dict:
    sources = p["must"] + p["goals"] or p["examples"] or [f"Core {w} workflow" for w in (_keywords(p["idea"]) or ["product"])[:2]]
    features = [{"title": (s[:1].upper() + s.split(":")[0][1:80]).rstrip("."), "description": f"{s}. Target users: {p['users'] or 'see brief'}.",
                 "priority": "must" if i == 0 else "should" if i < 3 else "could",
                 "rationale": "Proves the main value first" if i == 0 else "Needed for a usable MVP"}
                for i, s in enumerate(dict.fromkeys(sources))][:10]
    if market.get("originality") == "duplicate":
        recommendation, why = "reconsider", "A very similar project already exists on this platform; extend it instead."
    elif idea.get("clarity_score", 3) <= 2:
        recommendation, why = "refine", "The brief is too thin to plan reliably; answer the questions and add the missing fields."
    else:
        recommendation, why = "proceed", "The brief is clear enough to start with the MVP features below."
    return {
        "vision": f"{p['name']} lets {p['users'] or 'its users'} {sources[0][0].lower() + sources[0][1:]}.",
        "personas": [{"name": s, "needs": ["Get the job done quickly", "Know the status at every step"]}
                     for s in idea.get("target_segments", ["Primary user"])[:3]],
        "mvp_in_scope": [f["title"] for f in features if f["priority"] != "could"],
        "mvp_out_of_scope": ["Integrations beyond the MVP", "Advanced analytics"],
        "initial_features": features,
        "success_metrics": p["metrics"] or ["Weekly active users", "Task completion rate"],
        "recommendation": recommendation,
        "recommendation_rationale": f"[Simulated] {why}",
        "next_steps": ["Approve the idea to create the first requirements", "Analyse the 'must' requirement first"],
    }


# --- sprint planning ----------------------------------------------------------------------------

def _sprint_planner(ctx: str) -> dict:
    arabic = ar.is_arabic(ctx)
    capacity = int(re.search(r"Capacity: (\d+) points", ctx).group(1))
    match = re.search(r"# Candidate tasks \(approved backlog\)\n```json\n(.*?)\n```", ctx, re.S)
    tasks = json.loads(match.group(1)) if match else {}
    req_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    story_rank = {"must": 0, "should": 1, "could": 2, "wont": 3}
    order = sorted(tasks, key=lambda k: (req_rank.get(tasks[k]["requirement_priority"], 9),
                                         story_rank.get(tasks[k]["story_priority"], 9), int(k.split("-")[1])))
    selected: list[str] = []
    excluded: dict[str, str] = {}
    used = 0

    def closure(key, seen):
        """The task plus its unfinished dependencies, dependencies first; None if one cannot be planned."""
        result = []
        for dep in tasks[key]["depends_on"]:
            if dep["status"] == "done" or dep["key"] in selected or dep["key"] in seen:
                continue
            if dep["key"] not in tasks:
                return None
            sub_closure = closure(dep["key"], seen | {key})
            if sub_closure is None:
                return None
            result += [k for k in sub_closure if k not in result]
        return result + [key]

    for key in order:
        if key in selected:
            continue
        group = closure(key, set())
        if group is None:
            excluded[key] = ("يعتمد على مهمة لم تُعتمد بعد في قائمة العمل" if arabic
                             else "Depends on a task that is not in the approved backlog yet")
            continue
        points = sum(tasks[k]["points"] for k in group if k not in selected)
        if used + points <= capacity:
            selected += [k for k in group if k not in selected]
            used += points
        else:
            excluded[key] = (f"لا تتسع لها السعة المتبقية ({capacity - used} نقطة)" if arabic
                             else f"Does not fit the remaining capacity ({capacity - used} points)")
    stories = list(dict.fromkeys(tasks[k]["story"] for k in selected))
    if arabic:
        goal = "يستطيع المستخدمون: " + "، ".join(dict.fromkeys(tasks[k]["title"].split(": ", 1)[-1] for k in selected)) \
            if selected else "لا توجد مهام تتسع لها السعة"
        rationale = (f"[تخطيط محاكى] رُتبت المهام حسب أولوية المتطلب ثم القصة، وأُضيفت كل مهمة مع اعتمادياتها غير المنتهية "
                     f"ما دامت تتسع لها السعة. المختار {used} من {capacity} نقطة ويغطي القصص: {'، '.join(stories)}.")
        risks = ["[محاكاة] لم تُراعَ إجازات الفريق أو العطل"]
    else:
        goal = ("Users can: " + "; ".join(dict.fromkeys(tasks[k]["title"].split(": ", 1)[-1] for k in selected))
                if selected else "No task fits the capacity")
        rationale = (f"[Simulated plan] Tasks ranked by requirement then story priority; each taken with its unfinished "
                     f"dependencies while it fits. Selected {used} of {capacity} points, covering stories {', '.join(stories)}.")
        risks = ["[Simulated] Team leave and holidays were not considered"]
    return {"goal": goal, "selected_task_keys": selected, "rationale": rationale,
            "excluded": [{"task_key": k, "reason": excluded.get(k) or ("لم تُختر" if arabic else "Not selected")}
                         for k in tasks if k not in selected],
            "risks": risks}


# --- skill improver -------------------------------------------------------------------------

def _skill_improver(ctx: str) -> dict:
    body = _section(ctx, "Current skill") or ""
    body = re.sub(r"^```markdown\n|\n```$", "", body.strip())
    feedback = [line[2:].strip() for line in _section(ctx, "Feedback to learn from").splitlines() if line.startswith("- ")]
    version = re.search(r"Current version: (\d+)", ctx)
    lessons = "\n".join(f"- {f}" for f in feedback) or "- (no feedback)"
    heading = f"## Lessons learned (v{int(version.group(1)) + 1 if version else 2})"
    return {"revised_body": f"{body.rstrip()}\n\n{heading}\n\n{lessons}\n",
            "summary": f"[Simulated] Added {len(feedback)} lesson(s) from project feedback",
            "changes": [f"Learned: {f[:120]}" for f in feedback]}


# --- developer agents (phase 5) --------------------------------------------------------------

_HTML_TEST = """import unittest
from html.parser import HTMLParser
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "web" / "{slug}.html"


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.labels, self.inputs, self.h1, self._in_h1 = [], set(), [], "", False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == "label" and attrs.get("for"):
            self.labels.add(attrs["for"])
        if tag in ("input", "textarea", "select"):
            self.inputs.append(attrs.get("id"))
        self._in_h1 = tag == "h1"

    def handle_data(self, data):
        if self._in_h1:
            self.h1 += data


class Test{cls}Page(unittest.TestCase):
    def setUp(self):
        self.page = Page()
        self.page.feed(PAGE.read_text(encoding="utf-8"))

    def test_title_and_language(self):
        html = dict(self.page.tags[0][1]) if self.page.tags and self.page.tags[0][0] == "html" else {{}}
        self.assertTrue(html.get("lang"))
        self.assertEqual(self.page.h1.strip(), {title})

    def test_every_field_has_a_label(self):
        self.assertTrue(self.page.inputs)
        for field in self.page.inputs:
            self.assertIn(field, self.page.labels)

    def test_status_messages_are_announced(self):
        self.assertTrue(any(a.get("role") == "status" and a.get("aria-live") for _, a in self.page.tags))


if __name__ == "__main__":
    unittest.main()
"""

_PY_TEST = """import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import {slug}  # noqa: E402


class Test{cls}(unittest.TestCase):
    def test_every_acceptance_criterion_is_covered(self):
        self.assertEqual(len({slug}.ACCEPTANCE_CRITERIA), {count})
        for criterion in {slug}.ACCEPTANCE_CRITERIA:
            self.assertTrue({slug}.handles(criterion))

    def test_status(self):
        self.assertEqual({slug}.status()["task"], {key})
        self.assertTrue({slug}.status()["implemented"])


if __name__ == "__main__":
    unittest.main()
"""


def _developer(ctx: str) -> dict:
    match = re.search(r"^# Task (T-\d+) \((\w+)\): (.+)$", ctx, re.M)
    key, kind, title = (match.group(1), match.group(2), match.group(3).strip()) if match else ("T-0", "backend", "Task")
    criteria = [line[2:].strip() for line in _section(ctx, "Acceptance criteria").splitlines() if line.startswith("- ")]
    criteria = criteria or [title]
    slug = "t" + key.split("-")[1]
    cls = slug.upper()
    arabic = ar.is_arabic(ctx)
    retry = "# Previous attempt" in ctx
    lit = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    # failure scenarios (admin settings): each fails only the first round, so the recovery path can be watched
    from app.services.platform_settings import roll
    fixed = "# Feedback from review and testing" in ctx
    bug = not fixed and roll("tester_bug")
    finding = not fixed and roll("review_finding")
    failing = not retry and roll("dev_test_failure")
    if kind in ("frontend", "ux"):
        fields = "\n".join(
            f'    <label for="f{i}">{c}</label>\n    <input id="f{i}" name="f{i}">' for i, c in enumerate(criteria[:5], 1))
        page = (f'<!DOCTYPE html>\n<html lang="{"ar" if arabic else "en"}" dir="{"rtl" if arabic else "ltr"}">\n'
                f'<head><meta charset="utf-8"><title>{title}</title></head>\n<body>\n<main>\n  <h1>{title}</h1>\n'
                f'  <form>\n{fields}\n    <button type="submit">{"حفظ" if arabic else "Save"}</button>\n  </form>\n'
                + ('' if bug else '  <p role="status" aria-live="polite"></p>\n')
                + ('  <script>eval(location.hash.slice(1))</script>\n' if finding else '')
                + '</main>\n</body>\n</html>\n')
        files = [{"path": f"web/{slug}.html", "action": "write", "content": page},
                 {"path": f"tests/test_{slug}_page.py", "action": "write",
                  "content": _HTML_TEST.format(slug=slug, cls=cls, title=lit(title + (" (draft)" if failing else "")))
                  .replace("def test_status_messages_are_announced", "def _skipped_status_check" if bug else "def test_status_messages_are_announced")}]
        pattern = f"test_{slug}_page.py"
    else:
        # the bug: one criterion missed (or, with a single one, a subtly wrong version of it)
        covered = (criteria[:-1] if len(criteria) > 1 else [criteria[0] + " (partly)"]) if bug else criteria
        module = (f'"""{key}: simulated implementation of {lit(title)[1:-1]}."""\n\nTASK = {lit(key)}\nTITLE = {lit(title)}\n'
                  f"ACCEPTANCE_CRITERIA = {lit(covered)}\n\n\ndef handles(criterion: str) -> bool:\n"
                  f"    return criterion in ACCEPTANCE_CRITERIA\n\n\ndef status() -> dict:\n"
                  f'    return {{"task": TASK, "title": TITLE, "criteria": len(ACCEPTANCE_CRITERIA), "implemented": True}}\n'
                  + ("\n\ndef evaluate(expression: str):\n    return eval(expression)  # quick debugging helper\n"
                     if finding else ""))
        files = [{"path": f"src/{slug}.py", "action": "write", "content": module},
                 {"path": f"tests/test_{slug}.py", "action": "write",
                  "content": _PY_TEST.format(slug=slug, cls=cls, count=len(covered) + (1 if failing else 0), key=lit(key))}]
        pattern = f"test_{slug}.py"
    if arabic:
        summary = (f"[تنفيذ محاكى] نُفذت المهمة {key} «{title}» بملفات واختبارات تغطي {len(criteria)} من معايير القبول."
                   + (" عولجت مشكلة المحاولة السابقة." if retry else ""))
        issues = ["[محاكاة] التنفيذ توضيحي وليس منطق العمل الحقيقي."]
    else:
        summary = (f"[Simulated implementation] {key} '{title}': files and tests covering {len(criteria)} acceptance "
                   f"criteria." + (" Fixed the problem from the previous attempt." if retry else ""))
        issues = ["[Simulated] The implementation is illustrative, not the real business logic."]
    return {"summary": summary, "files": files,
            "test_command": ["python", "-m", "unittest", "discover", "-s", "tests", "-p", pattern],
            "commit_message": f"{key}: {title}"[:200], "known_issues": issues}


# --- quality agents (phase 6) ----------------------------------------------------------------

def _added_lines(ctx: str):
    """(file, line number in the new file, text) for every added line of the diff in the context."""
    diff = _section(ctx, "Diff")
    current, number = "", 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            number = int(match.group(1)) - 1 if match else 0
        elif line.startswith("+"):
            number += 1
            yield current, number, line[1:]
        elif not line.startswith("-"):
            number += 1


_SECURITY_PATTERNS = [
    (r"\beval\(|\bexec\(", "critical", "Dynamic code execution (eval/exec) on data", "Parse the data explicitly; never evaluate it",
     "تنفيذ كود ديناميكي (eval/exec) على بيانات", "حلّل البيانات صراحة ولا تنفذها"),
    (r"""(?i)\b(password|secret|api_key|apikey|token)\s*=\s*["'][^"']{4,}["']""", "critical", "Hard-coded secret",
     "Read it from configuration or a secret store", "سر مكتوب داخل الكود", "اقرأه من الإعدادات أو مخزن الأسرار"),
    (r"shell\s*=\s*True", "high", "Command run through a shell", "Pass an argument list without shell=True",
     "تنفيذ أمر عبر shell", "مرّر قائمة معاملات دون shell=True"),
    (r"verify\s*=\s*False", "high", "TLS certificate verification disabled", "Keep verification on",
     "تعطيل التحقق من شهادة TLS", "أبقِ التحقق مفعلاً"),
    (r"\.innerHTML\s*=", "medium", "HTML inserted from data (XSS risk)", "Use textContent or escape the data",
     "إدراج HTML من البيانات (خطر XSS)", "استخدم textContent أو هرّب البيانات"),
    (r"(?i)pickle\.loads|yaml\.load\((?!.*SafeLoader)", "high", "Unsafe deserialization", "Use a safe loader",
     "فك تسلسل غير آمن", "استخدم محمّلاً آمناً"),
]


def _review(ctx: str, security: bool) -> dict:
    arabic = ar.is_arabic(ctx)
    added = list(_added_lines(ctx))
    findings = []
    if security:
        for path, number, text in added:
            for pattern, severity, en, fix_en, ar_msg, fix_ar in _SECURITY_PATTERNS:
                if re.search(pattern, text):
                    findings.append({"severity": severity, "file": path, "line": number, "message": ar_msg if arabic else en,
                                     "suggestion": fix_ar if arabic else fix_en})
    else:
        files = {path for path, _, _ in added}
        if files and not any(p.startswith(("tests/", "test/", "qa/")) or "/tests/" in p or p.split("/")[-1].startswith("test_")
                             for p in files):
            findings.append({"severity": "high", "file": "", "line": 0,
                             "message": "لا توجد اختبارات آلية لهذا التغيير" if arabic else "The change has no automated tests",
                             "suggestion": "أضف اختبارات تغطي معايير القبول" if arabic else "Add tests covering the acceptance criteria"})
        for path, number, text in added:
            if re.search(r"\b(TODO|FIXME)\b", text):
                findings.append({"severity": "low", "file": path, "line": number,
                                 "message": "عمل غير مكتمل (TODO)" if arabic else "Unfinished work left in the code (TODO/FIXME)",
                                 "suggestion": "أكمله أو أنشئ مهمة له" if arabic else "Finish it or track it as a task"})
            if path.endswith(".py") and not path.split("/")[-1].startswith("test_") and re.match(r"\s*print\(", text):
                findings.append({"severity": "info", "file": path, "line": number,
                                 "message": "طباعة للتشخيص" if arabic else "Debug print", "suggestion":
                                 "استخدم logging" if arabic else "Use logging"})
    blocking = any(f["severity"] in ("critical", "high") for f in findings)
    who = ("مراجعة الأمان" if security else "مراجعة الكود") if arabic else ("Security review" if security else "Code review")
    if arabic:
        summary = f"[مراجعة محاكاة] {who}: {len(added)} سطراً مضافاً، {len(findings)} ملاحظة" + ("، يلزم تعديل." if blocking else "، مقبول.")
    else:
        summary = f"[Simulated review] {who}: {len(added)} added lines, {len(findings)} finding(s)" + (
            "; changes required." if blocking else "; approved.")
    return {"verdict": "request_changes" if blocking else "approve", "summary": summary, "findings": findings}


_QA_PY = """import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import {slug}  # noqa: E402

CRITERIA = {criteria}


class QA{cls}(unittest.TestCase):
{tests}
    def test_reports_implemented(self):
        self.assertTrue({slug}.status()["implemented"])


if __name__ == "__main__":
    unittest.main()
"""

_QA_HTML = """import unittest
from html.parser import HTMLParser
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "web" / "{slug}.html"


class Scan(HTMLParser):
    def __init__(self):
        super().__init__()
        self.attrs, self.labels, self.fields, self.text = [], set(), [], ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.attrs.append((tag, attrs))
        if tag == "label":
            self.labels.add(attrs.get("for"))
        if tag in ("input", "select", "textarea"):
            self.fields.append(attrs.get("id"))

    def handle_data(self, data):
        self.text += data


class QA{cls}Page(unittest.TestCase):
    def setUp(self):
        self.scan = Scan()
        self.scan.feed(PAGE.read_text(encoding="utf-8"))

    def test_screen_shows_the_task_title(self):
        self.assertIn({title}, self.scan.text)

    def test_fields_are_labelled_for_screen_readers(self):
        self.assertTrue(all(f in self.scan.labels for f in self.scan.fields))

    def test_feedback_is_announced(self):
        self.assertTrue(any(a.get("aria-live") for _, a in self.scan.attrs))

    def test_language_is_declared(self):
        self.assertTrue(any(t == "html" and a.get("lang") for t, a in self.scan.attrs))


if __name__ == "__main__":
    unittest.main()
"""


def _tester(ctx: str) -> dict:
    match = re.search(r"^# Task (T-\d+) \((\w+)\): (.+)$", ctx, re.M)
    key, title = (match.group(1), match.group(3).strip()) if match else ("T-0", "Task")
    slug = "t" + key.split("-")[1]
    cls = slug.upper()
    arabic = ar.is_arabic(ctx)
    files_section = _section(ctx, "Code under test")
    criteria = [line[2:].strip() for line in _section(ctx, "Acceptance criteria of the task").splitlines()
                if line.startswith("- ")]
    lit = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    if f"web/{slug}.html" in files_section:
        content = _QA_HTML.format(slug=slug, cls=cls, title=lit(title))
        cases = [("test_screen_shows_the_task_title", title, "high"), ("test_fields_are_labelled_for_screen_readers",
                 "Accessibility", "high"), ("test_feedback_is_announced", "Accessibility", "medium"),
                 ("test_language_is_declared", "Accessibility", "low")]
        expected = {"test_screen_shows_the_task_title": "The screen shows its title",
                    "test_fields_are_labelled_for_screen_readers": "Every field has a label",
                    "test_feedback_is_announced": "Status messages are announced", "test_language_is_declared":
                    "The page declares its language"}
    elif f"src/{slug}.py" in files_section:
        tests = "".join(f"    def test_criterion_{i}(self):\n        self.assertTrue({slug}.handles(CRITERIA[{i - 1}]))\n\n"
                        for i in range(1, len(criteria) + 1))
        content = _QA_PY.format(slug=slug, cls=cls, criteria=lit(criteria), tests=tests)
        cases = [(f"test_criterion_{i}", c, "high") for i, c in enumerate(criteria, 1)]
        cases.append(("test_reports_implemented", title, "medium"))
        expected = {name: scenario for name, scenario, _ in cases}
    else:
        sources = re.findall(r"^## (\S+\.py)$", files_section, re.M)
        tests = "".join(f"    def test_compiles_{i}(self):\n        py_compile.compile({lit(p)}, doraise=True)\n\n"
                        for i, p in enumerate(sources, 1)) or "    def test_nothing_to_check(self):\n        pass\n\n"
        content = f"import py_compile\nimport unittest\n\n\nclass QA{cls}(unittest.TestCase):\n{tests}\nif __name__ == \"__main__\":\n    unittest.main()\n"
        cases = [(f"test_compiles_{i}", p, "high") for i, p in enumerate(sources, 1)] or [("test_nothing_to_check", title, "low")]
        expected = {name: f"{scenario} is valid code" for name, scenario, _ in cases}
    name = f"qa/test_qa_{slug}.py"
    summary = (f"[اختبار محاكى] {len(cases)} اختباراً مستقلاً للمهمة {key} من معايير القبول الأصلية." if arabic else
               f"[Simulated testing] {len(cases)} independent tests for {key} from the original acceptance criteria.")
    return {"summary": summary, "files": [{"path": name, "action": "write", "content": content}],
            "test_command": ["python", "-m", "unittest", "discover", "-s", "qa", "-p", f"test_qa_{slug}.py"],
            "cases": [{"name": n, "scenario": sc, "severity": sev, "expected": expected[n]} for n, sc, sev in cases]}


def _reviewer(ctx: str) -> dict:
    if "# Review focus: ux" in ctx:
        return _ux_review(ctx)
    return _review(ctx, security="# Review focus: security" in ctx)  # the context names the reviewer's focus


# --- DevOps engineer (phase 7) -----------------------------------------------------------------

def _devops(ctx: str) -> dict:
    files_section = _section(ctx, "Repository files")
    paths = [line.strip() for line in files_section.splitlines() if line.strip() and not line.startswith("```")]
    commands = [line[2:].strip() for line in _section(ctx, "Test commands").splitlines() if line.startswith("- ")]
    arabic = ar.is_arabic(ctx)
    files, notes = [], []
    node = "package.json" in paths
    if "Dockerfile" not in paths:
        if node:
            docker = ("FROM node:22-slim\nWORKDIR /app\nCOPY package*.json ./\nRUN npm ci --omit=dev\nCOPY . .\n"
                      "USER node\nCMD [\"npm\", \"start\"]\n")
        else:
            docker = ("FROM python:3.12-slim\nENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1\nWORKDIR /app\n"
                      + ("COPY requirements.txt .\nRUN pip install --no-cache-dir -r requirements.txt\n"
                         if "requirements.txt" in paths else "")
                      + "COPY . .\nRUN useradd --system --uid 10001 app\nUSER app\n"
                      + "CMD [\"python\", \"-m\", \"http.server\", \"8000\"]\n")
        files.append({"path": "Dockerfile", "action": "write", "content": docker})
        files.append({"path": ".dockerignore", "action": "write",
                      "content": ".git\n.github\n__pycache__\n*.pyc\nnode_modules\n.env\n.env.*\n"})
    else:
        notes.append("الـ Dockerfile الحالي مناسب وأُبقي كما هو" if arabic else "Kept the existing Dockerfile")
    if not any(p.startswith(".github/workflows/") for p in paths):
        steps = "\n".join(f"      - run: {' '.join(c.split())}" for c in commands) or "      - run: echo \"No tests yet\""
        setup = ("      - uses: actions/setup-node@v4\n        with:\n          node-version: 22\n      - run: npm ci\n" if node else
                 "      - uses: actions/setup-python@v5\n        with:\n          python-version: \"3.12\"\n"
                 + ("      - run: pip install -r requirements.txt\n" if "requirements.txt" in paths else ""))
        workflow = ("name: CI\non:\n  pull_request:\n  push:\n    branches: [main]\npermissions:\n  contents: read\n"
                    "jobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n"
                    f"{setup}{steps}\n")
        files.append({"path": ".github/workflows/ci.yml", "action": "write", "content": workflow})
    else:
        notes.append("سير عمل CI الحالي مناسب" if arabic else "Kept the existing CI workflow")
    if arabic:
        summary = f"[تهيئة محاكاة] {len(files)} ملفاً للحاوية و CI، يشغّل {len(commands)} أمر اختبار."
    else:
        summary = f"[Simulated DevOps] {len(files)} file(s) for the container and CI, running {len(commands)} test command(s)."
    return {"summary": summary, "files": files, "notes": notes}


# --- UX across the cycle (phase 3) ------------------------------------------------------------

_UX_FIX = {"html-lang": "Add lang to <html>", "html-dir": "Add dir=\"rtl\"", "document-title": "Add a descriptive <title>",
           "viewport": "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
           "image-alt": "Describe the image in alt, or alt=\"\" if decorative", "label": "Associate a <label for>",
           "button-name": "Give the button visible text or aria-label", "link-name": "Give the link text",
           "page-has-h1": "Add one <h1> naming the screen", "heading-order": "Do not skip heading levels",
           "duplicate-id": "Make ids unique", "tabindex-positive": "Use the DOM order instead of positive tabindex",
           "status-messages": "Add a role=\"status\" (aria-live) region for state messages",
           "color-contrast": "Use colours with at least 4.5:1 contrast", "ux-microcopy": "Use the specified text"}
_UX_FIX_AR = {"html-lang": "أضف lang إلى <html>", "label": "اربط الحقل بعنصر <label for>", "status-messages":
              "أضف منطقة role=\"status\" لرسائل الحالة", "ux-microcopy": "استخدم النص المحدد في المواصفة",
              "color-contrast": "استخدم ألواناً بتباين 4.5:1 على الأقل"}


def _ux_review(ctx: str) -> dict:
    match = re.search(r"^# Automated accessibility and spec check\n```json\n(.*?)\n```", ctx, re.S | re.M)
    report = json.loads(match.group(1)) if match else {"violations": [], "checked": [], "not_checked": []}
    arabic = ar.is_arabic(ctx)
    findings = [{"severity": v["severity"], "file": v["file"], "line": v["line"],
                 "message": f"[WCAG {v['wcag']}] {v['message']}" if v["wcag"] != "UX spec" else v["message"],
                 "suggestion": (_UX_FIX_AR.get(v["rule"]) if arabic else None) or _UX_FIX.get(v["rule"], "Fix it")}
                for v in report["violations"]]
    if report.get("not_checked"):
        findings.append({"severity": "info", "file": "", "line": 0,
                         "message": ("ملفات لا تُفحص آلياً: " if arabic else "Not checked automatically: ")
                         + ", ".join(report["not_checked"]),
                         "suggestion": "راجعها يدوياً" if arabic else "Review them by hand"})
    shots = "attached" in _section(ctx, "Screenshots")
    blocking = any(f["severity"] in ("critical", "high") for f in findings)
    if arabic:
        summary = (f"[مراجعة UX محاكاة] فُحصت {len(report['checked'])} صفحة مقابل مواصفة UX ومعايير WCAG: "
                   f"{len(findings)} ملاحظة" + ("، ومعها لقطات شاشة" if shots else "") + ("؛ يلزم تعديل." if blocking else "؛ مقبول."))
    else:
        summary = (f"[Simulated UX review] {len(report['checked'])} page(s) checked against the UX spec and WCAG 2.2: "
                   f"{len(findings)} finding(s)" + (", with screenshots" if shots else "")
                   + ("; changes required." if blocking else "; approved."))
    return {"verdict": "request_changes" if blocking else "approve", "summary": summary, "findings": findings}


def _ux_revision(ctx: str) -> dict:
    match = re.search(r"^# Current UX specifications\n```json\n(.*?)\n```", ctx, re.S | re.M)
    current = json.loads(match.group(1)) if match else []
    new = re.search(r"^# Requirement (R-\d+) after the change\n(.*?)\n\n(.*?)(?=^# |\Z)", ctx, re.S | re.M)
    title, description = (new.group(2).strip(), " ".join(new.group(3).split())) if new else ("", "")
    old = re.search(r"^# Requirement (R-\d+) before the change\n(.*?)(?=^# |\Z)", ctx, re.S | re.M)
    old_text = " ".join(old.group(2).split()) if old else ""
    sentences = [x for x in re.split(r"(?<=[.!؟?])\s+", description) if x.strip()]
    added = [x for x in sentences if x not in old_text]  # what the edit added, else the start of the text
    first = (added or sentences or [title])[0][:160]
    arabic = ar.is_arabic(ctx)
    specs = []
    for spec in current:
        flow = list(spec.get("user_flow", [])) or ["Opens the screen"]
        step = (f"يراعي التغيير: {first}" if arabic else f"Handles the change: {first}")
        if step not in flow:
            flow.insert(max(len(flow) - 1, 0), step)
        microcopy = list(spec.get("microcopy", [])) + [{"element": "ملاحظة التغيير" if arabic else "Change note",
                                                        "text": first}]
        criteria = list(spec.get("ux_acceptance_criteria", [])) + [
            (f"تعكس الشاشة المتطلب المعدل: {title}" if arabic else f"The screen reflects the changed requirement: {title}")]
        specs.append({"story_ref": spec["story_ref"], "user_flow": flow, "screens": spec.get("screens") or [
            {"name": spec.get("title", "Screen"), "purpose": spec.get("story", ""), "key_elements": ["Primary action"]}],
                      "states": spec.get("states") or [{"state": "error", "behavior": "Explains what to do next"}],
                      "accessibility": spec.get("accessibility") or ["Keyboard reachable"], "microcopy": microcopy,
                      "ux_acceptance_criteria": criteria,
                      "usability_risks": list(spec.get("usability_risks", [])) + [
                          "قد لا يلاحظ المستخدمون المعتادون التغيير" if arabic else "Returning users may not notice the change"]})
    summary = (f"[مراجعة UX محاكاة] حُدّثت {len(specs)} مواصفة لتعكس: {first}" if arabic else
               f"[Simulated UX revision] Updated {len(specs)} spec(s) to reflect: {first}")
    return {"changes_summary": summary, "story_specs": specs}


# --- delivery planning ------------------------------------------------------------------------------------

def _plan_requirements(ctx: str) -> list[dict]:
    match = re.search(r"^# Requirements to plan.*?\n```json\n(.*?)\n```", ctx, re.S | re.M)
    return json.loads(match.group(1)) if match else []


def _requirements_learner(ctx: str) -> dict:
    arabic = ar.is_arabic(ctx)
    reqs = _plan_requirements(ctx)
    keys = {r["key"] for r in reqs}
    delivered = [l[2:] for l in _section(ctx, "Delivered so far").splitlines() if l.startswith("- {")]
    insights = []
    for r in reqs:
        deps = [x["requirement_key"] for x in r.get("related_requirements", [])
                if x.get("relation") == "depends_on" and x.get("requirement_key") in keys and x["requirement_key"] != r["key"]]
        open_points = [q for q in r.get("open_questions", []) + r.get("gaps", []) if q]
        rounds = r.get("analysis_rounds", [])
        notes = [f"{len(rounds)} analysis round(s)"] + [f"Owner: {x['owner_feedback']}" for x in rounds if x.get("owner_feedback")][:2]
        insights.append({"requirement_key": r["key"], "summary": r.get("summary") or r["title"],
                         "size_points": r.get("points", 0),
                         "readiness": "needs_answers" if len(open_points) > 2 else "ready",
                         "depends_on": deps, "enables": [], "risks": ([f"{len(open_points)} open question(s)"] if open_points else []),
                         "notes_from_history": notes})
    for i in insights:
        i["enables"] = [j["requirement_key"] for j in insights if i["requirement_key"] in j["depends_on"]]
    lessons = [("[محاكاة] من التسليم السابق: " if arabic else "[Simulated] From earlier delivery: ") + d for d in delivered[:3]]
    return {"insights": insights, "lessons_from_delivery": lessons,
            "cross_cutting": ["[محاكاة] تسجيل الدخول والبيانات المشتركة" if arabic else "[Simulated] Sign-in and shared data"]}


def _delivery_planner(ctx: str) -> dict:
    """Simulated plan: epics in phases by requirement priority (what others depend on first), and each phase's open
    tasks in dependency order, packed into sprints within the capacity."""
    arabic = ar.is_arabic(ctx)
    match = re.search(r"^# Backlog to plan.*?\n```json\n(.*?)\n```", ctx, re.S | re.M)
    epics = json.loads(match.group(1)) if match else {}
    capacity = int((re.search(r"^Sprint capacity: (\d+)", ctx, re.M) or [None, "20"])[1])
    learner = _json_block(ctx, "Requirements Learner")
    req_deps = {i["requirement_key"]: i.get("depends_on", []) for i in learner.get("insights", [])}
    band = {"critical": 0, "high": 0, "medium": 1, "low": 2}
    req_phase = {e["requirement"]: band.get(e["requirement_priority"], 1) for e in epics.values()}
    changed = True
    while changed:  # what a requirement depends on goes in the same phase or earlier
        changed = False
        for key, needed in req_deps.items():
            for dep in needed:
                if dep in req_phase and key in req_phase and req_phase[dep] > req_phase[key]:
                    req_phase[dep], changed = req_phase[key], True
    names = (["الأساس: القيمة الأولى", "التوسع", "التحسينات"] if arabic else ["Foundation: first value", "Expansion", "Improvements"])
    num = lambda k: int(k.split("-")[1])  # noqa: E731
    rank = {"must": 0, "should": 1, "could": 2, "wont": 3}
    phases, sprint_no = [], 0
    for index in sorted(set(req_phase.values())):
        keys = sorted([k for k, e in epics.items() if req_phase[e["requirement"]] == index], key=num)
        tasks = {t: info for k in keys for t, info in epics[k]["tasks"].items() if info["open"]}
        pending, ordered = sorted(tasks, key=num), []
        while pending:
            ready = [t for t in pending if not any(d in pending for d in tasks[t]["depends_on"])] or pending[:1]
            ready.sort(key=lambda t: (rank.get(tasks[t]["story_priority"], 9), num(t)))
            ordered.append(ready[0])
            pending.remove(ready[0])
        sprints, current, points = [], [], 0
        for t in ordered:
            if current and points + tasks[t]["points"] > capacity:
                sprints.append(current)
                current, points = [], 0
            current.append(t)
            points += tasks[t]["points"]
        if current:
            sprints.append(current)
        titles = ", ".join(epics[k]["title"] for k in keys)
        planned = []
        for chunk in sprints:
            sprint_no += 1
            stories = sorted({tasks[t]["story"] for t in chunk}, key=num)
            planned.append({"name": f"{'السبرنت' if arabic else 'Sprint'} {sprint_no}",
                            "goal": (f"إنجاز القصص {', '.join(stories)}" if arabic else f"Deliver stories {', '.join(stories)}"),
                            "task_keys": chunk,
                            "rationale": ("[محاكاة] بترتيب الاعتماديات ثم أولوية القصة، ضمن السعة" if arabic else
                                          "[Simulated] Dependency order, then story priority, within the capacity")})
        phases.append({"name": f"{'المرحلة' if arabic else 'Phase'} {len(phases) + 1}: {names[min(index, 2)]}",
                       "goal": (f"يستطيع المستخدمون: {titles}" if arabic else f"Users can: {titles}"),
                       "epic_keys": keys,
                       "rationale": ("[محاكاة] حسب أولوية المتطلب والاعتماديات" if arabic
                                     else "[Simulated] By requirement priority, with what others depend on first"),
                       "exit_criteria": [("كل مهام " if arabic else "Every task of ") + k + (" منجزة" if arabic else " done")
                                         for k in keys],
                       "sprints": planned})
    return {"summary": ("[محاكاة] تسليم الملحمات على مراحل، ولكل مرحلة سبرنتات مقترحة." if arabic else
                        "[Simulated] Deliver the epics in phases, each with suggested sprints."),
            "phases": phases, "deferred": [], "risks": ["[محاكاة] لم يُستدعَ نموذج" if arabic else "[Simulated] No model was called"]}


# --- graphic design ---------------------------------------------------------------------------------------------

def _graphic_designer(ctx: str) -> dict:
    """Simulated graphics: simple, distinct marks (a shape with the product's initial), and frames for animations."""
    import math
    name = (re.search(r"^# Project: (.+)$", ctx, re.M) or [None, "App"])[1].strip()
    variants = int((re.search(r"^Variants: (\d+)", ctx, re.M) or [None, "3"])[1])
    animated = bool(re.search(r"^Animated: yes", ctx, re.M))
    initial = next((c for c in name if c.isalnum()), "A").upper()
    palettes = [["#2563EB", "#FFFFFF"], ["#0F766E", "#F0FDFA"], ["#B45309", "#FFFBEB"], ["#7C3AED", "#F5F3FF"]]
    shapes = ['<circle cx="64" cy="64" r="56" fill="{0}"/>', '<rect x="10" y="10" width="108" height="108" rx="28" fill="{0}"/>',
              '<path d="M64 6 L122 64 L64 122 L6 64 Z" fill="{0}"/>', '<path d="M64 8 L116 38 L116 90 L64 120 L12 90 L12 38 Z" fill="{0}"/>']
    titles = ["Round mark", "Soft square", "Diamond", "Hexagon"]

    def svg(shape: str, fg: str, angle: float = 0, scale: float = 1.0) -> str:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">'
                f'<g transform="rotate({angle:.1f} 64 64) translate(64 64) scale({scale:.3f}) translate(-64 -64)">{shape}'
                f'<text x="64" y="80" font-family="Arial, sans-serif" font-size="48" font-weight="700" fill="{fg}" '
                f'text-anchor="middle">{initial}</text></g></svg>')

    base = re.search(r"^# Improve this existing design: “(.+?)”", ctx, re.M)
    feedback = _section(ctx, "What the owner wants changed").replace("Produce your output now.", "").strip()
    out = []
    for i in range(variants):
        bg, fg = palettes[i % 4]
        shape = shapes[i % 4].format(bg)
        if base:  # a revision: the same direction with a ring, one per variant
            shape = (shapes[titles.index(base.group(1))] if base.group(1) in titles else shapes[0]).format(bg) + \
                f'<circle cx="64" cy="64" r="{50 - 4 * i}" fill="none" stroke="{fg}" stroke-width="{3 + i}"/>'
            frames = [svg(shape, fg, angle=360 * n / 8) for n in range(8)] if animated else []
            out.append({"name": f"{base.group(1)} – revision {i + 1}",
                        "concept": f"[Simulated] Revision following the owner's notes: {feedback[:80] or 'refined'}",
                        "svg": svg(shape, fg), "animation_frames": frames, "palette": [bg, fg]})
            continue
        frames = [svg(shape, fg, angle=360 * n / 8, scale=1 + 0.06 * math.sin(2 * math.pi * n / 8)) for n in range(8)] if animated else []
        out.append({"name": titles[i % 4], "concept": f"[Simulated] {titles[i % 4].lower()} with the {name} initial",
                    "svg": svg(shape, fg), "animation_frames": frames, "palette": [bg, fg]})
    return {"variants": out, "usage_notes": ["[Simulated] Keep clear space of a quarter of the size around the mark",
                                             "[Simulated] Use the solid version on busy backgrounds"]}


def _task_ux_designer(ctx: str) -> dict:
    arabic = ar.is_arabic(ctx)
    title = (re.search(r"^# Task (T-\d+): (.+)$", ctx, re.M) or [None, "T-1", "the task"])[2].strip()
    variants = int((re.search(r"Variants: (\d+)", ctx) or [None, "1"])[1])
    t = (lambda a, e: a) if arabic else (lambda a, e: e)
    names = [t("مسار مباشر", "Direct path"), t("مسار موجَّه", "Guided path")]
    out = []
    for i in range(variants):
        steps = [{"screen": t("الرئيسية", "Home"), "user_action": t(f"يختار «{title}»", f"Chooses “{title}”"),
                  "system_response": t("تفتح الشاشة", "The screen opens")},
                 {"screen": title[:60], "user_action": t("يُدخل البيانات ويرسل", "Fills in and submits"),
                  "system_response": t("يتحقق ويحفظ ويعرض تأكيداً", "Validates, saves and confirms")}]
        if i == 1:
            steps.insert(1, {"screen": t("إرشاد", "Hint"), "user_action": t("يقرأ تلميحاً قصيراً", "Reads a short hint"),
                             "system_response": t("يعرض مثالاً", "Shows an example")})
        out.append({"name": names[i % 2], "summary": t(f"[محاكاة] {names[i % 2]} لإنجاز «{title}»", f"[Simulated] {names[i % 2]} to complete “{title}”"),
                    "flow": steps,
                    "states": [{"name": t("فارغة", "empty"), "when": t("لا بيانات بعد", "no data yet"), "shows": t("دعوة للبدء", "A call to start")},
                               {"name": t("تحميل", "loading"), "when": t("أثناء الحفظ", "while saving"), "shows": t("مؤشر تقدم", "A progress indicator")},
                               {"name": t("خطأ", "error"), "when": t("فشل الحفظ", "saving fails"), "shows": t("رسالة وإعادة محاولة", "A message and Retry")},
                               {"name": t("نجاح", "success"), "when": t("بعد الحفظ", "after saving"), "shows": t("تأكيد", "A confirmation")}],
                    "interactions": [t("زر رئيسي واحد لكل شاشة", "One primary button per screen")],
                    "messages": [t("هذا الحقل مطلوب", "This field is required")],
                    "accessibility": [t("ترتيب تركيز منطقي وتسميات للحقول", "Logical focus order and labelled fields")],
                    "edge_cases": [t("انقطاع الاتصال أثناء الإرسال", "Connection lost while submitting")]})
    return {"variants": out}


def _ui_designer(ctx: str) -> dict:
    arabic = ar.is_arabic(ctx)
    title = (re.search(r"^# Task (T-\d+): (.+)$", ctx, re.M) or [None, "T-1", "the task"])[2].strip()
    variants = int((re.search(r"Variants: (\d+)", ctx) or [None, "2"])[1])
    t = (lambda a, e: a) if arabic else (lambda a, e: e)
    looks = [("Clean light", "#2563EB", "#FFFFFF", "#0F172A"), ("Calm dark", "#38BDF8", "#0F172A", "#E2E8F0"),
             ("Warm", "#B45309", "#FFFBEB", "#1C1917")]
    out = []
    for i in range(variants):
        name, accent, bg, fg = looks[i % 3]
        html = (f'<style>.s{i}{{background:{bg};color:{fg};padding:24px;min-height:320px}}.s{i} h1{{font-size:22px;margin:0 0 12px}}'
                f'.s{i} input{{width:100%;box-sizing:border-box;padding:12px;border:1px solid #94a3b8;border-radius:10px;font-size:16px}}'
                f'.s{i} button{{margin-top:14px;width:100%;min-height:44px;border:0;border-radius:10px;background:{accent};color:#fff;font-size:16px}}'
                f'.s{i} button:focus{{outline:3px solid {fg};outline-offset:2px}}@media(min-width:768px){{.s{i}{{max-width:520px;margin:auto}}}}</style>'
                f'<div class="s{i}"><h1>{title}</h1><label>{t("الاسم", "Name")}<input placeholder="{t("اكتب هنا", "Type here")}"></label>'
                f'<button>{t("حفظ", "Save")}</button></div>')
        out.append({"name": t(f"[محاكاة] {name}", f"[Simulated] {name}"), "concept": t("اتجاه بصري بسيط وواضح", "A simple, clear visual direction"),
                    "palette": [accent, bg, fg], "typography": t("خطوط النظام، 22/16", "System fonts, 22/16"),
                    "screens": [{"name": title[:60], "purpose": t("إنجاز المهمة", "Complete the task"), "html": html,
                                 "responsive": [t("عمود واحد على الجوال، 520 بكسل وسط الشاشة على سطح المكتب", "One column on mobile, centred 520 px on desktop")],
                                 "states": [t("تركيز ظاهر، زر بارتفاع 44 بكسل", "Visible focus ring, 44 px button")]}]})
    return {"variants": out, "notes": [t("[محاكاة] مسافات 12/14/24 بكسل", "[Simulated] Spacing 12/14/24 px")]}


def _in_folder(files: list[dict], only_qa: bool) -> tuple[int | None, str]:
    """A simulated agent working in the task's folder: it writes its files into the copy and runs the tests through
    the test script's endpoint, as Claude Code would with tools/task-test.sh. (exit code, output) of that run."""
    import uuid as _uuid
    from pathlib import Path as _Path
    from app.llm import reading
    from app.db.session import SessionLocal
    from app.services import agent_work
    work = reading.current_work()
    if not work:
        return None, ""
    root = _Path(work["local"])
    for change in files:
        target = root / change["path"]
        if change.get("action") == "delete":
            target.unlink(missing_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(change["content"])
    run_id = _uuid.UUID(work["env"]["TASK_TEST_URL"].rstrip("/").split("/")[-2])
    with SessionLocal() as db:
        result = agent_work.test(db, run_id, work["env"]["TASK_TEST_TOKEN"],
                                 [c["path"] for c in files if c.get("action") != "delete"
                                  and ("qa/" if only_qa else "test") in c["path"]][:5] if only_qa else [])
    return result["exit_code"], result["output"]


def _working_developer(ctx: str) -> dict:
    data = _developer(ctx)
    code, _ = _in_folder(data["files"], only_qa=False)
    return {"summary": data["summary"] + (f" (tests run in the folder: exit code {code})" if code is not None else ""),
            "test_command": data["test_command"], "commit_message": data["commit_message"],
            "known_issues": data["known_issues"], "knowledge": data.get("knowledge", [])}


def _working_tester(ctx: str) -> dict:
    data = _tester(ctx)
    _in_folder(data["files"], only_qa=True)
    return {"summary": data["summary"], "test_command": data["test_command"], "cases": data["cases"]}


BUILDERS = {
    schemas.ProductOwnerOutput.__name__: lambda ctx: _without_answered(ctx, _product_owner(ctx)),
    schemas.BusinessAnalystOutput.__name__: _business_analyst,
    schemas.UxDesignerOutput.__name__: _ux_designer,
    schemas.SolutionArchitectOutput.__name__: _solution_architect,
    schemas.QaOutput.__name__: _qa_tester,
    schemas.ScrumMasterOutput.__name__: _scrum_master,
    OpenApiOutput.__name__: _api_designer,
    IntegrationGuideOutput.__name__: _technical_writer,
    PrototypeOutput.__name__: _ui_prototyper,
    "SkillImprovementOutput": _skill_improver,
    "SprintPlanOutput": _sprint_planner,
    "DevOutput": _developer,
    "WorkOutput": _working_developer,
    "TesterWorkOutput": _working_tester,
    "ReviewOutput": _reviewer,
    "TesterOutput": _tester,
    "DevOpsOutput": _devops,
    "UxRevisionOutput": _ux_revision,
    IdeaAnalysisOutput.__name__: _idea_analyst,
    "LearnerOutput": _requirements_learner,
    "GraphicDesignOutput": _graphic_designer,
    "TaskUxOutput": _task_ux_designer,
    "UiDesignOutput": _ui_designer,
    "DeliveryPlanOutput": _delivery_planner,
    JourneyOutput.__name__: _experience_designer,
    MarketResearchOutput.__name__: _market_researcher,
    ProductStrategyOutput.__name__: _product_strategist,
    "StackProfileDraft": lambda ctx: _environment_engineer(ctx),
}
