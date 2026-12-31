"""Cross-agent consistency checks. Problems are sent back to the agent for one repair attempt."""
from app.agents import schemas


def story_refs(po: schemas.ProductOwnerOutput) -> list[str]:
    return [story.ref for feature in po.features for story in feature.stories]


def _unknown(refs, known: set[str], what: str) -> list[str]:
    return [f"Unknown {what} '{ref}'. Valid refs: {', '.join(sorted(known))}" for ref in refs if ref not in known]


def check_product_owner(out: schemas.ProductOwnerOutput) -> list[str]:
    problems = []
    if not out.features:
        problems.append("No features were produced")
    refs = [f.ref for f in out.features] + story_refs(out)
    duplicates = {r for r in refs if refs.count(r) > 1}
    if duplicates:
        problems.append(f"Duplicate refs: {', '.join(sorted(duplicates))}")
    for feature in out.features:
        if not feature.stories:
            problems.append(f"Feature {feature.ref} has no stories")
        for story in feature.stories:
            if not story.acceptance_criteria:
                problems.append(f"Story {story.ref} has no acceptance criteria")
    return problems


def check_business_analyst(out: schemas.BusinessAnalystOutput, stories: set[str], requirement_keys: set[str]) -> list[str]:
    problems = []
    for rule in out.business_rules:
        problems += _unknown(rule.story_refs, stories, "story ref")
    problems += _unknown([e.story_ref for e in out.edge_cases], stories, "story ref")
    problems += _unknown([c.story_ref for c in out.additional_acceptance_criteria], stories, "story ref")
    for rel in out.related_requirements:
        if rel.requirement_key not in requirement_keys:
            problems.append(f"Requirement key '{rel.requirement_key}' does not exist in this project")
    return problems


def check_ux_designer(out: schemas.UxDesignerOutput, stories: set[str]) -> list[str]:
    covered = [spec.story_ref for spec in out.story_specs]
    problems = _unknown(covered, stories, "story ref")
    problems += [f"Story {ref} has no UX spec" for ref in sorted(stories - set(covered))]
    problems += [f"Story {spec.story_ref} has no UX acceptance criteria"
                 for spec in out.story_specs if not spec.ux_acceptance_criteria]
    return problems


def check_architect(out: schemas.SolutionArchitectOutput, stories: set[str]) -> list[str]:
    problems = []
    for endpoint in out.api_endpoints:
        problems += _unknown(endpoint.story_refs, stories, "story ref")
    for entity in out.data_entities:
        problems += _unknown(entity.story_refs, stories, "story ref")
    return problems


def check_qa(out: schemas.QaOutput, stories: set[str]) -> list[str]:
    covered = [s.story_ref for s in out.test_scenarios]
    problems = _unknown(covered, stories, "story ref")
    problems += [f"Story {ref} has no test scenario" for ref in sorted(stories - set(covered))]
    return problems


def check_scrum_master(out: schemas.ScrumMasterOutput, stories: set[str]) -> list[str]:
    task_refs = [t.ref for t in out.tasks]
    problems = _unknown([t.story_ref for t in out.tasks], stories, "story ref")
    problems += [f"Story {ref} has no tasks" for ref in sorted(stories - {t.story_ref for t in out.tasks})]
    duplicates = {r for r in task_refs if task_refs.count(r) > 1}
    if duplicates:
        problems.append(f"Duplicate task refs: {', '.join(sorted(duplicates))}")
    known = set(task_refs)
    for task in out.tasks:
        problems += _unknown(task.depends_on, known, f"dependency of {task.ref}")
    cycle = find_cycle({t.ref: [d for d in t.depends_on if d in known] for t in out.tasks})
    if cycle:
        problems.append(f"Dependency cycle: {' -> '.join(cycle)}")
    return problems


def find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    visiting, done = set(), set()

    def visit(node, path):
        if node in visiting:
            return path[path.index(node):] + [node]
        if node in done:
            return None
        visiting.add(node)
        for nxt in graph.get(node, []):
            found = visit(nxt, path + [node])
            if found:
                return found
        visiting.discard(node)
        done.add(node)
        return None

    for start in graph:
        found = visit(start, [])
        if found:
            return found
    return None
