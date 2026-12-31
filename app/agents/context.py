"""Compact context for agents.

Agent CLIs and models have a prompt limit. Earlier agents' outputs are passed as compact JSON (real UTF-8 text, no
indentation: Arabic written as \\uXXXX escapes and indented JSON made prompts several times longer), and when a
context is still over its budget, long texts and long lists are shortened step by step, keeping the structure (keys,
refs, priorities) the next agent relies on.
"""
import json

from app.core.config import settings

# Shortening steps: (longest kept string, longest kept list); applied until the value fits
STEPS = ((1500, 200), (600, 80), (300, 40), (160, 25), (90, 15))


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _shorten(value, max_str: int, max_list: int):
    if isinstance(value, str):
        return value if len(value) <= max_str else value[:max_str] + "…"
    if isinstance(value, list):
        kept = [_shorten(v, max_str, max_list) for v in value[:max_list]]
        return kept + ([f"… {len(value) - max_list} more"] if len(value) > max_list else [])
    if isinstance(value, dict):
        return {k: _shorten(v, max_str, max_list) for k, v in value.items()}
    return value


def fit(value, budget: int) -> tuple[str, bool]:
    """Compact JSON of `value` within `budget` characters if shortening can get it there. Returns (text, shortened)."""
    text = compact(value)
    if len(text) <= budget:
        return text, False
    for max_str, max_list in STEPS:
        text = compact(_shorten(value, max_str, max_list))
        if len(text) <= budget:
            break
    return text, True


def budget() -> int:
    """Characters allowed for one agent's whole context (the user message)."""
    return settings.agent_context_max_chars


def json_sections(outputs: list[tuple[str, dict]], room: int) -> list[str]:
    """`# Output of the <agent>` sections sharing `room` characters, each shortened only as much as needed."""
    sections = []
    sizes = {name: len(compact(value)) for name, value in outputs}
    total = sum(sizes.values()) or 1
    for name, value in outputs:
        share = room if total <= room else max(300, int(room * sizes[name] / total))
        text, shortened = fit(value, share)
        note = "\n(Long texts and lists in this output were shortened to fit the prompt limit.)" if shortened else ""
        sections.append(f"# Output of the {name}\n```json\n{text}\n```{note}")
    return sections


# --- digests: what each agent needs from the earlier agents ------------------------------------------------------
# Passing every earlier output in full made each agent's prompt bigger than the last (the Scrum Master read
# everything). A digest keeps the refs, titles, priorities and criteria the consumer relies on, and drops the rest.

def _cut(text, n: int = 200):
    text = text or ""
    return text if len(text) <= n else text[:n] + "…"


def _po(out: dict, consumer: str) -> dict:
    if consumer == "business_analyst":
        return out  # the Business Analyst works directly on the Product Owner's stories
    return {"summary": _cut(out.get("summary"), 400),
            "features": [{"ref": f.get("ref"), "title": f.get("title"), "priority": f.get("priority"),
                          "description": _cut(f.get("description"), 160),
                          "stories": [{k: s.get(k) for k in ("ref", "title", "as_a", "i_want", "so_that", "priority",
                                                             "acceptance_criteria")} for s in f.get("stories", [])]}
                         for f in out.get("features", [])]}


def _ba(out: dict, consumer: str) -> dict:
    rules = [{"ref": r.get("ref"), "story_refs": r.get("story_refs"), "rule": _cut(r.get("rule"), 240)}
             for r in out.get("business_rules", [])]
    if consumer == "scrum_master":
        return {"business_rules": rules}
    return {"business_rules": rules,
            "edge_cases": [{"story_ref": e.get("story_ref"), "scenario": _cut(e.get("scenario"), 200),
                            "expected_behavior": _cut(e.get("expected_behavior"), 200)} for e in out.get("edge_cases", [])],
            "additional_acceptance_criteria": out.get("additional_acceptance_criteria", [])}


def _ux(out: dict, consumer: str) -> dict:
    specs = out.get("story_specs", [])
    if consumer == "scrum_master":
        return {"story_specs": [{"story_ref": s.get("story_ref"), "screens": [x.get("name") for x in s.get("screens", [])]}
                                for s in specs]}
    if consumer == "solution_architect":
        return {"story_specs": [{"story_ref": s.get("story_ref"),
                                 "screens": [{"name": x.get("name"), "key_elements": x.get("key_elements")} for x in s.get("screens", [])],
                                 "states": [x.get("state") for x in s.get("states", [])]} for s in specs]}
    return {"story_specs": [{"story_ref": s.get("story_ref"), "screens": [x.get("name") for x in s.get("screens", [])],
                             "states": [{"state": x.get("state"), "behavior": _cut(x.get("behavior"), 160)} for x in s.get("states", [])],
                             "ux_acceptance_criteria": s.get("ux_acceptance_criteria", [])} for s in specs]}


def _sa(out: dict, consumer: str) -> dict:
    endpoints = [{"method": e.get("method"), "path": e.get("path"), "story_refs": e.get("story_refs")}
                 for e in out.get("api_endpoints", [])]
    result = {"components": [{"name": c.get("name"), "kind": c.get("kind")} for c in out.get("components", [])],
              "api_endpoints": endpoints}
    if consumer == "scrum_master":
        result["data_entities"] = [e.get("name") for e in out.get("data_entities", [])]
    return result


def _qa(out: dict, consumer: str) -> dict:
    return {"test_scenarios": [{"story_ref": t.get("story_ref"), "title": t.get("title"), "type": t.get("type")}
                               for t in out.get("test_scenarios", [])]}


DIGESTS = {"product_owner": _po, "business_analyst": _ba, "ux_designer": _ux, "solution_architect": _sa,
           "qa_tester": _qa}


def digest(source: str, output: dict, consumer: str | None) -> dict:
    """What `consumer` needs from `source`'s output (the full output when digests are off)."""
    if settings.agent_context_mode != "digest" or consumer is None or source not in DIGESTS:
        return output
    try:
        return DIGESTS[source](output, consumer)
    except (AttributeError, TypeError):  # an unexpected shape: pass it as it is (still shortened to the budget)
        return output


# --- skipped agents: an empty output of the right shape -------------------------------------------------------

def empty_output(model) -> dict:
    """A valid, empty instance of an agent's output type, for an agent the owner chose to skip."""
    import types
    import typing

    from pydantic import BaseModel

    def empty(annotation):
        origin, args = typing.get_origin(annotation), typing.get_args(annotation)
        if origin in (list, typing.List):
            return []
        if origin is typing.Literal:
            return args[0]
        if origin in (typing.Union, types.UnionType):
            return None if type(None) in args else empty(args[0])
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            return {n: empty(f.annotation) for n, f in annotation.model_fields.items()}
        return {str: "", int: 0, float: 0.0, bool: False, dict: {}}.get(annotation, None)

    return model.model_validate(empty(model)).model_dump(mode="json")
