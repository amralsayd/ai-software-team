"""The agent that improves a skill from the feedback collected while using it."""
from pydantic import BaseModel, Field

from app.agents.specs import AgentSpec


class SkillImprovementOutput(BaseModel):
    revised_body: str = Field(description="The complete improved skill body in Markdown (without frontmatter)")
    summary: str = Field(description="One sentence: what changed and why")
    changes: list[str] = Field(description="Each concrete change, tied to the feedback that motivated it")


SKILL_IMPROVER = AgentSpec(
    key="skill_improver",
    display_name="Skill Improver",
    output_type=SkillImprovementOutput,
    instructions="""
Improve a skill (reusable instructions that agents apply) using the feedback collected while agents used it
in a project: owner comments on analyses, outputs that needed repair, and warnings that remained.
- Keep everything in the skill that still holds; change only what the feedback shows is missing or wrong.
- Turn each piece of recurring feedback into a concrete, checkable rule, step, or example.
- Do not add project-specific facts that would not hold for the next requirement in the same project.
- Return the whole revised body, not a diff.
""",
)
