"""Agents that turn an analysed requirement into deliverable files."""
from pydantic import BaseModel, Field

from app.agents.specs import AgentSpec


class OpenApiOutput(BaseModel):
    openapi_yaml: str = Field(description="Complete OpenAPI 3.1 document in YAML")
    assumptions: list[str] = Field(description="Decisions you made that the analysis did not specify")


class IntegrationGuideOutput(BaseModel):
    markdown: str = Field(description="The complete integration guide in GitHub-flavoured Markdown")


class PrototypeFile(BaseModel):
    path: str = Field(description="File name such as index.html, styles.css, app.js (no folders)")
    content: str


class PrototypeOutput(BaseModel):
    files: list[PrototypeFile]
    screens: list[str] = Field(description="Names of the UX screens the prototype implements")
    notes: list[str]


API_DESIGNER = AgentSpec(
    key="api_designer",
    display_name="API Designer",
    output_type=OpenApiOutput,
    instructions="""
Write a complete OpenAPI 3.1 specification (YAML) for the API designed in the analysis report.
- Include every endpoint from the architecture, with operationId, summary, tags (one per feature),
  path/query parameters, request bodies, all realistic responses (2xx, 400, 401, 403, 404, 409, 422 where they apply),
  and reusable schemas under components/schemas derived from the data entities.
- Add `x-stories: [S-n, ...]` to each operation with the story keys it serves.
- Give every schema property a type and an example; encode business rules as constraints or descriptions.
- Use bearer authentication unless the analysis says otherwise; add a `servers` entry with a placeholder URL.
""",
)

TECHNICAL_WRITER = AgentSpec(
    key="technical_writer",
    display_name="Technical Writer",
    output_type=IntegrationGuideOutput,
    instructions="""
Write an integration guide for developers who will consume or build against this feature.
Sections: Overview; Concepts (use the glossary); Authentication; Endpoints (purpose, request, response,
errors, and an example call for each); Typical flows (step by step, matching the UX user flows);
Error handling and retries; Business rules the client must respect; Testing checklist (from the test scenarios);
Open questions. Use the OpenAPI specification when it is provided; never contradict it.
""",
)

UI_PROTOTYPER = AgentSpec(
    key="ui_prototyper",
    display_name="UI Prototyper",
    output_type=PrototypeOutput,
    instructions="""
Build a clickable, self-contained HTML/CSS/JavaScript prototype of the screens in the UX specification.
- Files: index.html, styles.css, app.js (more .html/.css/.js files only if really needed). No folders.
- Implement every screen named in the UX spec, navigable in the order of the user flows, with a small
  control panel to switch each screen between its specified states (empty, loading, error, success, ...).
- Use the exact microcopy from the spec. Meet the accessibility requirements: semantic HTML, labels,
  visible focus, keyboard navigation, aria-live for status messages, sufficient contrast.
- Fully offline: no external URLs, fonts, images, CDNs, fetch, XMLHttpRequest, WebSocket, or eval.
  Use inline SVG or CSS for any graphics. Use realistic sample data.
- If the output language is Arabic, write the interface in Arabic with <html lang="ar" dir="rtl"> and CSS logical
  properties so the layout reads right to left.
""",
)

DELIVERABLE_AGENTS = [API_DESIGNER, TECHNICAL_WRITER, UI_PROTOTYPER]
