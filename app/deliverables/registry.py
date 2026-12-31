"""Deliverable types and which ones fit a given analysed requirement."""
from dataclasses import dataclass


@dataclass(frozen=True)
class DeliverableType:
    key: str
    title: str
    description: str
    produced_by: str  # "system" (generated from the analysis data) or an agent key
    requires: tuple[str, ...] = ()


TYPES: dict[str, DeliverableType] = {t.key: t for t in [
    DeliverableType("openapi", "OpenAPI specification + Swagger viewer",
                    "openapi.yaml / openapi.json validated against the OpenAPI spec, and swagger.html to browse it",
                    "api_designer"),
    DeliverableType("postman_collection", "Postman collection",
                    "Postman v2.1 collection generated from the OpenAPI spec, with environment variables and status tests",
                    "system", requires=("openapi",)),
    DeliverableType("integration_guide", "Integration guide",
                    "Markdown guide: authentication, endpoints with examples, flows, errors, business rules, test checklist",
                    "technical_writer"),
    DeliverableType("html_prototype", "HTML/CSS/JS prototype",
                    "Clickable offline prototype of every UX screen with a state switcher", "ui_prototyper"),
    DeliverableType("screen_flows", "Screen flows",
                    "User flow diagram per story with screens, states and microcopy (Markdown + Mermaid)", "system"),
    DeliverableType("diagrams", "Diagrams",
                    "Mermaid diagrams: backlog map, task dependencies, components, data model (ER), concept map", "system"),
    DeliverableType("excel_workbook", "Excel workbook",
                    "Stories, acceptance criteria, UX specs, test scenarios, tasks, API endpoints, traceability, concepts",
                    "system"),
]}

ORDER = ["openapi", "postman_collection", "integration_guide", "html_prototype", "screen_flows", "diagrams",
         "excel_workbook"]

UNAVAILABLE = {
    "figma": "Figma's API cannot create design files. Generate the HTML prototype and import it into Figma "
             "with an HTML-to-Figma import plugin.",
    "images": "Rendering screenshots needs a headless browser in the API container; not installed yet. "
              "Open the HTML prototype or render the Mermaid diagrams instead.",
}


REASONS_AR = [
    (r"^(\d+) API endpoint\(s\) in the design$", r"\1 نقطة API في التصميم"),
    (r"^No API endpoints in the design$", "لا توجد نقاط API في التصميم"),
    (r"^Lets testers call the designed endpoints$", "يتيح للمختبرين استدعاء نقاط الـ API المصممة"),
    (r"^API or integration components need consumer documentation$", "مكونات الـ API أو التكامل تحتاج توثيقاً لمن يستخدمها"),
    (r"^Nothing to integrate with$", "لا يوجد ما يُتكامل معه"),
    (r"^(\d+) screen\(s\) in the UX specification$", r"\1 شاشة في مواصفة تجربة المستخدم"),
    (r"^No screens in the UX specification$", "لا توجد شاشات في مواصفة تجربة المستخدم"),
    (r"^(\d+) story user flow\(s\)$", r"\1 مسار مستخدم"),
    (r"^No user flows$", "لا توجد مسارات مستخدم"),
    (r"^Backlog, dependencies, components and data model at a glance$", "قائمة العمل والاعتماديات والمكونات ونموذج البيانات في لمحة"),
    (r"^Everything in one sheet for planning and review$", "كل شيء في ملف واحد للتخطيط والمراجعة"),
]


def _localize_options(options: list[dict], lang: str) -> list[dict]:
    if lang != "ar":
        return options
    import re

    from app.guide import DELIVERABLES_AR
    for option in options:
        title, description = DELIVERABLES_AR[option["type"]]
        option["title"] = title
        if option["available"]:
            option["description"] = description
            for pattern, replacement in REASONS_AR:
                if re.match(pattern, option["reason"]):
                    option["reason"] = re.sub(pattern, replacement, option["reason"])
                    break
        else:
            option["reason"] = description
    return options


def recommend(outputs: dict, lang: str = "en") -> list[dict]:
    return _localize_options(_recommend(outputs), lang)


def _recommend(outputs: dict) -> list[dict]:
    """Which deliverables fit this requirement, based on what the analysis actually contains."""
    arch, ux = outputs.get("solution_architect", {}), outputs.get("ux_designer", {})
    endpoints = len(arch.get("api_endpoints", []))
    integrations = [c for c in arch.get("components", []) if c.get("kind") == "integration"]
    screens = sum(len(s.get("screens", [])) for s in ux.get("story_specs", []))
    flows = sum(1 for s in ux.get("story_specs", []) if s.get("user_flow"))
    reasons = {
        "openapi": (endpoints > 0, f"{endpoints} API endpoint(s) in the design" if endpoints else "No API endpoints in the design"),
        "postman_collection": (endpoints > 0, "Lets testers call the designed endpoints" if endpoints else "No API endpoints in the design"),
        "integration_guide": (endpoints > 0 or bool(integrations),
                              "API or integration components need consumer documentation"
                              if endpoints or integrations else "Nothing to integrate with"),
        "html_prototype": (screens > 0, f"{screens} screen(s) in the UX specification" if screens else "No screens in the UX specification"),
        "screen_flows": (flows > 0, f"{flows} story user flow(s)" if flows else "No user flows"),
        "diagrams": (True, "Backlog, dependencies, components and data model at a glance"),
        "excel_workbook": (True, "Everything in one sheet for planning and review"),
    }
    return [{"type": key, "title": TYPES[key].title, "description": TYPES[key].description,
             "produced_by": TYPES[key].produced_by, "recommended": reasons[key][0], "reason": reasons[key][1],
             "available": True} for key in ORDER] + [
        {"type": key, "title": key.capitalize(), "description": "", "produced_by": None, "recommended": False,
         "reason": reason, "available": False} for key, reason in UNAVAILABLE.items()]
