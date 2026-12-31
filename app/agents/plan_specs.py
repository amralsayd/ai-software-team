"""Delivery planning: the Requirements Learner and the Delivery Planner.

Between requirement analysis and sprints. The Learner reads every analysed requirement card with its analysis history
(rounds, owner feedback and answers, the approved backlog, links between requirements) and what earlier phases
delivered; the Planner turns that into ordered delivery phases, each with several requirements.
"""
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.specs import AgentSpec


# --- Requirements Learner ----------------------------------------------------------------------------------

class RequirementInsight(BaseModel):
    requirement_key: str = Field(description="R-n, exactly as in the context")
    summary: str = Field(description="What the requirement delivers, in one or two sentences")
    size_points: int = Field(description="Total estimate of its tasks (from the context), 0 if unknown")
    readiness: Literal["ready", "needs_answers", "risky"] = Field(
        description="ready: analysed and clear; needs_answers: open questions remain; risky: big unknowns")
    depends_on: list[str] = Field(description="Requirement keys that must be delivered before (or together with) it")
    enables: list[str] = Field(description="Requirement keys it unblocks")
    risks: list[str]
    notes_from_history: list[str] = Field(
        description="What the analysis history teaches: changes the owner asked for, answers given, rejected rounds")


class LearnerOutput(BaseModel):
    insights: list[RequirementInsight] = Field(description="One per requirement to plan")
    lessons_from_delivery: list[str] = Field(
        description="What earlier phases and sprints taught (velocity, bugs, rework); empty before the first phase")
    cross_cutting: list[str] = Field(description="Concerns shared by several requirements (sign-in, data, offline, ...)")


# --- Delivery Planner --------------------------------------------------------------------------------------

class SuggestedSprint(BaseModel):
    name: str = Field(description="Short name, e.g. 'Sprint 1: scanning'")
    goal: str = Field(description="What users can do at the end of the sprint")
    task_keys: list[str] = Field(description="Backlog task keys (T-n) delivered in this sprint, in working order")
    rationale: str = Field(description="Why these tasks together: order, dependencies, priority, capacity")


class PlannedPhase(BaseModel):
    name: str = Field(description="Short name, e.g. 'Phase 1: scan and compare'")
    goal: str = Field(description="What users can do when the phase is delivered")
    epic_keys: list[str] = Field(description="Backlog epics (F-n) delivered in this phase, in order")
    rationale: str = Field(description="Why these epics, and why at this point")
    exit_criteria: list[str] = Field(description="How the owner knows the phase is done")
    sprints: list[SuggestedSprint] = Field(
        description="Suggested sprints covering every open task of the phase's epics, each within the sprint capacity")


class DeferredEpic(BaseModel):
    epic_key: str
    reason: str


class DeliveryPlanOutput(BaseModel):
    summary: str = Field(description="The delivery strategy in two or three sentences")
    phases: list[PlannedPhase] = Field(description="Ordered delivery phases; the first is delivered first")
    deferred: list[DeferredEpic] = Field(description="Epics left out of every phase, with the reason")
    risks: list[str]


REQUIREMENTS_LEARNER = AgentSpec(
    key="requirements_learner",
    display_name="Requirements Learner",
    output_type=LearnerOutput,
    instructions="""
Understand every requirement card before delivery is planned, from its analysis history and from what has been
delivered so far.
- For each requirement to plan: summarise what it delivers, take its size from the task estimates, and judge its
  readiness (open questions, gaps, rejected or repeated analysis rounds make it less ready).
- Find the dependencies between requirements: the relations the analysis recorded, shared concepts and data, and
  what must exist first (sign-in before personal data, scanning before price history, ...).
- Learn from the history: the owner's feedback and answers in each analysis round, and decisions taken.
- When phases or sprints were already delivered, learn from their results (finished and unfinished work, bugs,
  velocity) so the next phase is planned better.
- Name the concerns several requirements share.
""",
)

DELIVERY_PLANNER = AgentSpec(
    key="delivery_planner",
    display_name="Delivery Planner",
    output_type=DeliveryPlanOutput,
    instructions="""
Plan how the backlog is delivered: phases of epics, and the sprints of each phase.
- The backlog lists the ready epics (features) with their stories and tasks: priority, estimate, status and the
  tasks each one depends on. Put every epic in exactly one phase, or in deferred with a reason.
- Order by what is needed first: dependencies before what depends on them, then priority (requirement priority
  critical, high, medium, low; story priority must, should, could), then what proves the main value early and
  reduces risk. Epics of requirements that still need answers go later.
- Each phase delivers something a user can use and groups epics that belong together. Give it a goal, the reason for
  its contents and position, and exit criteria the owner can check.
- Suggest the sprints of each phase: every open task of its epics in exactly one sprint, tasks it depends on in the
  same or an earlier sprint, each sprint within the sprint capacity given in the context, related tasks together
  (finish whole stories: backend, frontend and testing tasks of a story in the same sprint when they fit), and a goal
  a user would understand. Use the velocity and the lessons from earlier delivery.
- Name the delivery risks.
""",
)

PLAN_PIPELINE = [REQUIREMENTS_LEARNER, DELIVERY_PLANNER]


def check_learner(out: LearnerOutput, keys: list[str]) -> list[str]:
    seen = [i.requirement_key for i in out.insights]
    problems = [f"{k} is not a requirement to plan" for k in seen if k not in keys]
    missing = [k for k in keys if k not in seen]
    if missing:
        problems.append("Give an insight for every requirement: " + ", ".join(missing))
    return problems


def check_delivery_plan(out: DeliveryPlanOutput, epics: dict[str, dict], capacity: int,
                        depends: dict[str, list[str]] | None = None) -> list[str]:
    """epics: F-n -> {"requirement": R-n, "tasks": {T-n: {"points", "depends_on": [T-n], "open": bool}}}.
    Every epic in one phase or deferred; every open task of a phase's epics in one of its sprints; sprints within
    the capacity; a task's dependencies done or in the same or an earlier sprint; requirement dependencies
    (from the Learner) in the same or an earlier phase."""
    problems: list[str] = []
    placed: dict[str, int] = {}
    for index, phase in enumerate(out.phases):
        if not phase.epic_keys:
            problems.append(f"Phase '{phase.name}' has no epics")
        for key in phase.epic_keys:
            if key not in epics:
                problems.append(f"{key} is not an epic to plan")
            elif key in placed:
                problems.append(f"{key} is in more than one phase")
            else:
                placed[key] = index
    for item in out.deferred:
        if item.epic_key in placed:
            problems.append(f"{item.epic_key} is both planned and deferred")
    missing = [k for k in epics if k not in placed and k not in {d.epic_key for d in out.deferred}]
    if missing:
        problems.append("Place every epic in a phase or defer it with a reason: " + ", ".join(missing))
    if not out.phases:
        problems.append("Plan at least one phase")
    # sprints
    task_epic = {t: e for e, info in epics.items() for t in info["tasks"]}
    all_tasks = {t: info for e in epics.values() for t, info in e["tasks"].items()}
    order: dict[str, int] = {}
    sprint_index = 0
    for phase in out.phases:
        own = {t for e in phase.epic_keys if e in epics for t, info in epics[e]["tasks"].items() if info["open"]}
        seen: set[str] = set()
        for sprint in phase.sprints:
            points = 0
            for key in sprint.task_keys:
                if key not in all_tasks:
                    problems.append(f"{key} is not a backlog task")
                elif key not in own:
                    problems.append(f"{key} is not an open task of phase '{phase.name}'")
                elif key in order:
                    problems.append(f"{key} is in more than one sprint")
                else:
                    order[key] = sprint_index
                    seen.add(key)
                    points += all_tasks[key]["points"]
            if points > capacity:
                problems.append(f"Sprint '{sprint.name}' is {points} points but the capacity is {capacity}")
            if not sprint.task_keys:
                problems.append(f"Sprint '{sprint.name}' has no tasks")
            sprint_index += 1
        left = sorted(own - seen)
        if left:
            problems.append(f"Put every open task of phase '{phase.name}' in a sprint: " + ", ".join(left))
    for key, index in order.items():
        for dep in all_tasks[key]["depends_on"]:
            if dep in all_tasks and all_tasks[dep]["open"] and order.get(dep, 10**6) > index:
                problems.append(f"{key} depends on {dep}, which is not done and not in the same or an earlier sprint")
    for epic, index in placed.items():
        for dep_req in (depends or {}).get(epics[epic]["requirement"], []):
            for other, other_index in placed.items():
                if epics[other]["requirement"] == dep_req and other_index > index:
                    problems.append(f"{epic} needs {dep_req} ({other}), which is planned in a later phase")
    return list(dict.fromkeys(problems))
