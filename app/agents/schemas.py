"""Structured outputs of the requirement-analysis agents.

Items are cross-referenced inside one analysis run with short refs (F1, S1, T1, ...).
The system replaces them with permanent project keys (F-12, S-40, T-103) when it saves the draft.
"""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Priority = Literal["must", "should", "could", "wont"]
Relation = Literal["depends_on", "conflicts_with", "refines", "duplicates", "related_to"]


class OwnerQuestion(BaseModel):
    """A question for the project owner, with answers the owner can pick from."""
    question: str
    suggested_answers: list[str] = Field(
        description="2 to 5 likely answers the owner can pick from; an empty list when the answer must be written")
    multiple: bool = Field(description="True when several suggested answers can be chosen together")


def question_text(item) -> str:
    """The text of a question stored as a plain string (older runs) or as an OwnerQuestion dict."""
    return item if isinstance(item, str) else (item or {}).get("question", "")


def coerce_questions(value):
    """Older runs stored questions as plain strings."""
    if isinstance(value, list):
        return [{"question": q, "suggested_answers": [], "multiple": False} if isinstance(q, str) else q for q in value]
    return value


class ConceptDraft(BaseModel):
    name: str = Field(description="Domain term in singular form, e.g. 'Exam attempt'. Reuse glossary names when they match.")
    definition: str = Field(description="One-sentence definition in the language of the business")


# --- Product Owner -----------------------------------------------------------

class StoryDraft(BaseModel):
    ref: str = Field(description="Run-local reference: S1, S2, ... unique across all features")
    title: str
    as_a: str = Field(description="User role")
    i_want: str = Field(description="Capability")
    so_that: str = Field(description="Benefit")
    priority: Priority
    acceptance_criteria: list[str] = Field(description="Testable criteria, preferably Given/When/Then")


class FeatureDraft(BaseModel):
    ref: str = Field(description="Run-local reference: F1, F2, ...")
    title: str
    description: str
    business_value: str
    priority: Priority
    stories: list[StoryDraft]


class ProductOwnerOutput(BaseModel):
    summary: str = Field(description="What the requirement asks for, in two or three sentences")
    goals: list[str]
    features: list[FeatureDraft]
    concepts: list[ConceptDraft]
    open_questions: list[OwnerQuestion] = Field(description="Questions the project owner must answer")

    _old_questions = field_validator("open_questions", mode="before")(coerce_questions)


# --- Business Analyst --------------------------------------------------------

class BusinessRule(BaseModel):
    ref: str = Field(description="BR1, BR2, ...")
    story_refs: list[str]
    rule: str


class EdgeCase(BaseModel):
    story_ref: str
    scenario: str
    expected_behavior: str


class Gap(BaseModel):
    description: str
    question_for_owner: str


class RequirementRelation(BaseModel):
    requirement_key: str = Field(description="Key of an existing requirement from the context, e.g. R-3")
    relation: Relation
    rationale: str


class StoryCriterion(BaseModel):
    story_ref: str
    criterion: str


class BusinessAnalystOutput(BaseModel):
    business_rules: list[BusinessRule]
    edge_cases: list[EdgeCase]
    gaps: list[Gap]
    additional_acceptance_criteria: list[StoryCriterion]
    related_requirements: list[RequirementRelation]
    concepts: list[ConceptDraft]


# --- UX Designer -------------------------------------------------------------

class Screen(BaseModel):
    name: str
    purpose: str
    key_elements: list[str]


class UiState(BaseModel):
    state: Literal["empty", "loading", "error", "success", "partial", "offline", "permission_denied"]
    behavior: str


class Microcopy(BaseModel):
    element: str
    text: str


class StoryUxSpec(BaseModel):
    story_ref: str
    user_flow: list[str] = Field(description="Ordered steps the user takes")
    screens: list[Screen]
    states: list[UiState]
    accessibility: list[str] = Field(description="Concrete WCAG 2.2 AA requirements for this story")
    microcopy: list[Microcopy]
    ux_acceptance_criteria: list[str] = Field(description="Testable UX criteria")
    usability_risks: list[str]


class Persona(BaseModel):
    name: str
    needs: list[str]


class UxDesignerOutput(BaseModel):
    personas: list[Persona]
    design_principles: list[str]
    story_specs: list[StoryUxSpec] = Field(description="One spec for every story")


# --- Solution Architect ------------------------------------------------------

class Component(BaseModel):
    name: str
    kind: Literal["backend", "frontend", "data", "integration", "infrastructure"]
    responsibility: str


class ApiEndpoint(BaseModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str
    purpose: str
    story_refs: list[str]


class DataEntity(BaseModel):
    name: str
    fields: list[str]
    story_refs: list[str]


class TechnicalRisk(BaseModel):
    risk: str
    mitigation: str


class Decision(BaseModel):
    decision: str
    rationale: str


class SubProjectProposal(BaseModel):
    name: str = Field(description="Short lowercase name, e.g. admin-portal, api, worker")
    description: str = Field(description="What it is and what it delivers")
    technology: str = Field(default="", description="What it would be built with, if it matters")
    reason: str = Field(description="Why this requirement needs it as its own sub-project")


class SolutionArchitectOutput(BaseModel):
    components: list[Component]
    api_endpoints: list[ApiEndpoint]
    data_entities: list[DataEntity]
    technical_risks: list[TechnicalRisk]
    decisions: list[Decision]
    sub_projects: list[SubProjectProposal] = Field(
        default_factory=list, max_length=3,
        description="Only when the requirement needs a separate deliverable that fits none of the project's existing "
                    "sub-projects (another app, a service, a portal); usually empty. The owner decides.")


# --- QA / Test designer -------------------------------------------------------

class TestScenarioDraft(BaseModel):
    __test__ = False
    story_ref: str
    title: str
    type: Literal["functional", "edge", "negative", "ux", "accessibility", "integration"]
    steps: list[str]
    expected_result: str


class QaOutput(BaseModel):
    test_scenarios: list[TestScenarioDraft] = Field(description="At least one per story; cover UX and accessibility criteria too")
    coverage_notes: list[str]


# --- Scrum Master ------------------------------------------------------------

class TaskDraft(BaseModel):
    ref: str = Field(description="T1, T2, ...")
    story_ref: str
    title: str
    type: Literal["backend", "frontend", "ux", "testing", "devops"]
    description: str
    acceptance_criteria: list[str]
    estimate_points: Literal[1, 2, 3, 5, 8, 13]
    depends_on: list[str] = Field(description="Refs of tasks that must finish first")
    needs_graphics: bool = Field(default=False, description="True when the task needs a logo, icons, an illustration "
                                                            "or an animation created from scratch")


class ScrumMasterOutput(BaseModel):
    tasks: list[TaskDraft]
    sprint_goal_suggestion: str
    delivery_risks: list[str]


PIPELINE_OUTPUTS = [ProductOwnerOutput, BusinessAnalystOutput, UxDesignerOutput, SolutionArchitectOutput,
                    QaOutput, ScrumMasterOutput]
