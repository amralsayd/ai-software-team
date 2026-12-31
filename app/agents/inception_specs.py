"""Idea analysis (inception): the first stage of a new project.

    project brief + links + images -> Idea Analyst -> Market Researcher -> Product Strategist
    -> recommendation (proceed / refine / reconsider) -> owner decision
    -> on approval the proposed features become the project's first requirements.
"""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.agents.schemas import OwnerQuestion, coerce_questions
from app.agents.specs import AgentSpec

Level = Literal["low", "medium", "high"]


# --- Idea Analyst ----------------------------------------------------------------------------------

class Assumption(BaseModel):
    assumption: str
    risk: Level = Field(description="How damaging it is if the assumption is wrong")
    how_to_validate: str


class IdeaRisk(BaseModel):
    risk: str
    likelihood: Level
    mitigation: str


class IdeaAnalysisOutput(BaseModel):
    summary: str = Field(description="The idea restated precisely in two or three sentences")
    problem_statement: str
    value_proposition: str
    target_segments: list[str]
    clarity_score: int = Field(description="1-5: how complete and unambiguous the brief is")
    clarity_gaps: list[str] = Field(description="What is missing or ambiguous in the brief")
    assumptions: list[Assumption]
    risks: list[IdeaRisk]
    questions: list[OwnerQuestion] = Field(description="Questions the owner should answer before building")

    _old_questions = field_validator("questions", mode="before")(coerce_questions)


# --- Market Researcher -------------------------------------------------------------------------------

class SimilarIdea(BaseModel):
    name: str
    url: str = Field(description="Public URL if known, otherwise an empty string")
    kind: Literal["direct_competitor", "indirect_alternative", "open_source", "benchmark_provided", "internal_project"]
    similarities: list[str]
    differences: list[str]
    lessons: list[str] = Field(description="What to copy or avoid")


class BenchmarkReview(BaseModel):
    url: str
    takeaway: str


class MarketResearchOutput(BaseModel):
    similar_ideas: list[SimilarIdea]
    benchmark_reviews: list[BenchmarkReview] = Field(description="One review for every link the owner provided")
    market_gaps: list[str]
    differentiators: list[str] = Field(description="How this project can stand out")
    originality: Literal["novel", "differentiated", "crowded", "duplicate"]
    originality_rationale: str


# --- Product Strategist --------------------------------------------------------------------------------

class Persona(BaseModel):
    name: str
    needs: list[str]


class ProposedFeature(BaseModel):
    title: str
    description: str = Field(description="What the requirement asks for, written so it can be analysed later")
    priority: Literal["must", "should", "could"]
    rationale: str


class RefinedBrief(BaseModel):
    """The project brief rewritten to match the analysis and every answer the owner gave."""
    description: str = Field(description="The idea in a few sentences, as it now stands")
    problem: str
    target_users: str = Field(description="Who will use it: segments, roles, countries")
    goals: list[str]
    constraints: str = Field(description="Decided scope limits, technology, countries, data sources, regulation")
    success_metrics: list[str]
    notes: str = Field(description="Other decisions taken from the owner's answers")


class TechnologySuggestion(BaseModel):
    """What the product is built with; the owner confirms it. Any technology: a known one (preset) or described."""
    description: str = Field(description="The stack in words, specific enough to build its environment, e.g. "
                                         "'Laravel 11 web app with MySQL', 'Flutter app for Android', 'SwiftUI iOS app'")
    preset: str = Field(default="", description="The key of a technology the platform already has (listed in the "
                                                "context) when one fits exactly; else empty")
    reason: str = Field(description="Why this fits the idea: the platform the users need, offline needs, the scope")


class ProductStrategyOutput(BaseModel):
    vision: str
    personas: list[Persona]
    mvp_in_scope: list[str]
    mvp_out_of_scope: list[str]
    initial_features: list[ProposedFeature] = Field(description="Candidate first requirements for the project")
    success_metrics: list[str]
    recommendation: Literal["proceed", "refine", "reconsider"]
    recommendation_rationale: str
    next_steps: list[str]
    refined_brief: RefinedBrief | None = Field(
        default=None, description="The brief updated with the analysis and the owner's answers; applied on approval")
    technology: TechnologySuggestion | None = Field(
        default=None, description="The technology to build the product with; the owner confirms it before any code")


# --- Experience Designer -------------------------------------------------------------------------------

class EntryPoint(BaseModel):
    name: str = Field(description="How people arrive, e.g. 'Store listing', 'Shared link', 'Scan from the home screen'")
    who: str = Field(description="Which persona arrives this way")
    lands_on: str = Field(description="Ref of the first screen they see (SC1, SC2, ...)")


class Screen(BaseModel):
    ref: str = Field(description="SC1, SC2, ...")
    name: str
    purpose: str
    key_elements: list[str] = Field(description="The main content and actions on the screen")
    first_run: bool = Field(description="True when it is part of the first-time experience (welcome, sign-up, permissions)")


class FlowStep(BaseModel):
    screen_ref: str
    action: str = Field(description="What the person does on this screen")
    result: str = Field(description="What happens next")


class Flow(BaseModel):
    name: str
    persona: str
    goal: str
    steps: list[FlowStep]


class JourneyOutput(BaseModel):
    entry_points: list[EntryPoint]
    screens: list[Screen] = Field(description="The initial screens of the MVP, from first launch to the main tasks")
    flows: list[Flow] = Field(description="The main journeys through the screens, one per key goal")
    first_run_experience: list[str] = Field(description="What a first-time user goes through, in order")
    navigation: str = Field(description="How the main screens are reached (tabs, menu, home actions)")
    open_ux_questions: list[str]


def check_journey(out: JourneyOutput) -> list[str]:
    refs = {s.ref for s in out.screens}
    problems = [f"Entry point '{e.name}' lands on unknown screen {e.lands_on}" for e in out.entry_points if e.lands_on not in refs]
    problems += [f"Flow '{f.name}' uses unknown screen {st.screen_ref}" for f in out.flows for st in f.steps
                 if st.screen_ref not in refs]
    if not out.flows:
        problems.append("Describe at least one flow")
    return problems


IDEA_ANALYST = AgentSpec(
    key="idea_analyst",
    display_name="Idea Analyst",
    output_type=IdeaAnalysisOutput,
    instructions="""
Assess a new project idea before anything is built.
- Restate the idea, the problem, and the value proposition precisely.
- Score how clear and complete the brief is (1-5) and list what is missing.
- Identify the target segments.
- List the assumptions the idea depends on, how risky each is, and how to validate it cheaply.
- List the main risks (product, market, technical, legal) with mitigations.
- Check the brief's Main requirements, Pages, Screens and Features: restate any item that is unclear and note gaps
  between them and the rest of the idea.
- Ask the questions the owner must answer before building. Use the attached images and examples as evidence.
  Never ask again a question the owner already answered (see "Owner answers"); treat those answers as decisions.
  For each question give 2 to 5 suggested answers the owner can pick from (realistic options for this idea), and
  say whether several can be chosen together; leave the suggestions empty only when the answer must be written.
""",
)

MARKET_RESEARCHER = AgentSpec(
    key="market_researcher",
    display_name="Market Researcher",
    output_type=MarketResearchOutput,
    web_research=True,
    instructions="""
Find out whether similar ideas already exist and what can be learned from them.
- List similar products, services or open-source projects you know of (direct competitors and indirect
  alternatives). Only name real products you are confident exist; give their public URL when you know it.
- Review every benchmark link the owner provided and state the main takeaway.
- Flag projects on this platform that look similar (they are listed in the context) as internal_project.
- Identify market gaps and how this project can differentiate.
- Judge originality: novel, differentiated, crowded, or duplicate, and explain why.
""",
)

PRODUCT_STRATEGIST = AgentSpec(
    key="product_strategist",
    display_name="Product Strategist",
    output_type=ProductStrategyOutput,
    instructions="""
Turn the idea, the analysis and the market research into a product direction.
- Write the product vision and the personas.
- Define the MVP: what is in scope and what is explicitly out of scope.
- Propose the initial features as requirements (title, description, priority, rationale). Include every feature or
  requirement the owner added (see "Features and requirements the owner added"), and cover every item of the brief's
  Main requirements, Pages, Screens and Features (a requirement of its own, or part of one, keeping the owner's
  specification). Write each description
  so the requirement-analysis agents can analyse it later. Prioritise what proves the riskiest assumptions first.
- Define success metrics.
- Recommend: proceed, refine (the brief needs work first), or reconsider (duplicate, crowded without a
  differentiator, or not viable), with the rationale and next steps.
- Write refined_brief: the project's brief rewritten so it matches the idea as analysed and every answer the owner
  gave. Keep the owner's own facts and wording where they are still right, fill the empty fields, and move decided
  answers into the matching field (target users, constraints, goals, success metrics; the rest in notes). It replaces
  the brief when the owner approves.
- Suggest the technology (technology): the stack that best fits what the users need (a mobile app, a website, an API,
  a script...), in words specific enough to build its environment, with the reason. Name a technology the platform
  already has (see "# Technologies the platform has") when one fits; otherwise describe it: the platform builds its
  environment on demand. If the project already has a fixed technology (see "# Technology"), keep it.
""",
)

EXPERIENCE_DESIGNER = AgentSpec(
    key="experience_designer",
    display_name="Experience Designer",
    output_type=JourneyOutput,
    instructions="""
Design how people will meet and move through the product, before any requirement is analysed.
- Entry points: every way a persona arrives (store listing, link, notification, QR code, web search, invitation),
  and the first screen each lands on.
- Initial screens of the MVP (SC1, SC2, ...): from the first launch (welcome, sign-up, permissions such as the camera)
  to the screens of the main tasks; the purpose and key elements of each.
- Flows: one per key goal of each persona, step by step through the screens (action, result). Cover the proposed
  MVP features, including the ones the owner added.
- Every item of the brief's Pages and Screens becomes a screen, with the elements the owner specified; the brief's
  Features and Main requirements are covered by the flows.
- The first-run experience in order, and the main navigation.
- UX questions the owner should decide.
""",
)

INCEPTION_PIPELINE = [IDEA_ANALYST, MARKET_RESEARCHER, PRODUCT_STRATEGIST, EXPERIENCE_DESIGNER]


def check_market(out: MarketResearchOutput, provided_urls: list[str]) -> list[str]:
    reviewed = {r.url.rstrip("/") for r in out.benchmark_reviews}
    return [f"The provided link {url} has no benchmark review" for url in provided_urls if url.rstrip("/") not in reviewed]


def check_strategy(out: ProductStrategyOutput) -> list[str]:
    problems = []
    if not any(f.priority == "must" for f in out.initial_features):
        problems.append("Propose at least one 'must' feature for the MVP")
    titles = [f.title.strip().lower() for f in out.initial_features]
    if len(set(titles)) != len(titles):
        problems.append("Initial feature titles must be unique")
    return problems


def check_idea(out: IdeaAnalysisOutput) -> list[str]:
    return [] if 1 <= out.clarity_score <= 5 else ["clarity_score must be between 1 and 5"]
