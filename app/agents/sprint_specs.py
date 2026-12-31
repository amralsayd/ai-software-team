"""Sprint planning by the Scrum Master."""
from pydantic import BaseModel, Field

from app.agents.specs import AgentSpec


class ExcludedTask(BaseModel):
    task_key: str
    reason: str


class SprintPlanOutput(BaseModel):
    goal: str = Field(description="One sentence: what users can do at the end of the sprint")
    selected_task_keys: list[str] = Field(description="Permanent task keys (T-n) to take into the sprint")
    rationale: str = Field(description="Why this selection: value, dependencies, risk, capacity")
    excluded: list[ExcludedTask] = Field(description="Every candidate not selected, with the reason")
    risks: list[str]


SPRINT_PLANNER = AgentSpec(
    key="scrum_master",
    display_name="Scrum Master",
    output_type=SprintPlanOutput,
    instructions="""
Plan the next sprint from the approved backlog given in the context.
- Select tasks whose total estimate fits the sprint capacity (use the previous velocity when it is given).
- Order by value: the requirement and story priorities first, then tasks that unblock others, then risk reduction.
- Respect dependencies: if you select a task, every task it depends on must be done already or also selected.
- Prefer finishing whole stories (backend, frontend and testing tasks together) over starting many stories.
- Write a sprint goal a user would understand, explain the selection, and give a reason for every candidate you
  leave out. Name the delivery risks.
""",
)


def check_plan(out: SprintPlanOutput, candidates: dict[str, dict], capacity: int) -> list[str]:
    """candidates: task key -> {"points": int, "depends_on": [{"key", "status"}]}"""
    problems = [f"{key} is not a candidate task" for key in out.selected_task_keys if key not in candidates]
    chosen = [k for k in out.selected_task_keys if k in candidates]
    if len(set(chosen)) != len(chosen):
        problems.append("A task is selected more than once")
    total = sum(candidates[k]["points"] for k in set(chosen))
    if total > capacity:
        problems.append(f"The selection is {total} points but the capacity is {capacity}")
    for key in set(chosen):
        for dep in candidates[key]["depends_on"]:
            if dep["status"] != "done" and dep["key"] not in chosen:
                problems.append(f"{key} depends on {dep['key']}, which is neither done nor selected")
    accounted = set(chosen) | {e.task_key for e in out.excluded}
    missing = sorted(set(candidates) - accounted)
    if missing:
        problems.append("Give a reason for every candidate left out: " + ", ".join(missing))
    return problems
