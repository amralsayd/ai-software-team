"""The agents' questions to the owner, the owner's answers, and continuing an analysis with them.

Idea analysis: the Idea Analyst's `questions`. Requirement analysis: the Product Owner's `open_questions` and the
Business Analyst's gap questions. Questions may come with suggested answers (pick one, or several when `multiple`).

Answers live on the run:
    draft_answers   saved with "Save answers", while the analysis waits for a decision
    answers         the history across rounds; every decision (approve, reject, request changes) moves the drafts
                    here, and a new round starts with the whole history, so nothing saved is ever lost and the agents
                    see every earlier decision (and never ask the same question twice).
"""
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.workflow import Approval, WorkflowRun

CONTEXT_TITLE = "Owner answers to earlier questions"


def _draft(value) -> dict:
    """Drafts were plain strings before choices existed."""
    return {"answer": value, "selected": []} if isinstance(value, str) else dict(value or {})


def questions_for(run: WorkflowRun) -> list[dict]:
    """Every question the run's agents asked, with its suggestions and the answer saved for it (draft or history)."""
    out = run.state_snapshot.get("outputs", {})
    asked: list[tuple[str, object]] = []
    asked += [("idea_analyst", q) for q in (out.get("idea_analyst") or {}).get("questions", [])]
    asked += [("product_owner", q) for q in (out.get("product_owner") or {}).get("open_questions", [])]
    asked += [("business_analyst", g.get("question_for_owner", "")) for g in (out.get("business_analyst") or {}).get("gaps", [])]
    drafts = {q: _draft(v) for q, v in (run.state_snapshot.get("draft_answers") or {}).items()}
    answered = {a["question"]: a for a in history(run)}
    seen, result = set(), []
    for agent, item in asked:
        q = item if isinstance(item, str) else item or {}
        text = (q if isinstance(q, str) else q.get("question", "")).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        saved = drafts.get(text) or answered.get(text) or {}
        result.append({"question": text, "asked_by": agent,
                       "options": [] if isinstance(q, str) else list(q.get("suggested_answers") or []),
                       "multiple": False if isinstance(q, str) else bool(q.get("multiple")),
                       "answer": saved.get("answer", ""), "selected": list(saved.get("selected") or []),
                       "note": saved.get("note", "")})
    return result


def history(run: WorkflowRun | None) -> list[dict]:
    return list((run.state_snapshot.get("answers") or []) if run else [])


def carried(run: WorkflowRun | None) -> list[dict]:
    """What a new round starts with: the history plus any drafts not yet moved into it."""
    if run is None:
        return []
    merged = {a["question"]: a for a in history(run)}
    for question, value in (run.state_snapshot.get("draft_answers") or {}).items():
        draft = _draft(value)
        if draft.get("answer"):
            merged[question] = {**merged.get(question, {}), "question": question, **draft}
    return list(merged.values())


def context_section(answers: list[dict]) -> list[str]:
    """Lines for an agent's context: each answered question as `## Q:` followed by the answer."""
    if not answers:
        return []
    lines = ["", f"# {CONTEXT_TITLE} (decided by the owner; use them and do not ask them again)"]
    for item in answers:
        lines += [f"## Q: {item['question']}", item["answer"]]
    return lines


def as_feedback(answers: list[dict], comment: str | None) -> str:
    """The text recorded as the decision comment and passed to the agents as feedback."""
    parts = [f"Q: {a['question']}\nA: {a['answer']}" for a in answers]
    if (comment or "").strip():
        parts.append(comment.strip())
    return "\n\n".join(parts)


def clean(answers: list[dict], asked: list[dict]) -> list[dict]:
    """Keep answered questions the run asked (or the owner added). The answer text is the chosen suggestions (only
    ones offered; one unless the question allows several) followed by the owner's own words."""
    known = {q["question"]: q for q in asked}
    result, seen = [], set()
    for item in answers:
        question = (item.get("question") or "").strip()
        if not question or question in seen or not (question in known or item.get("added")):
            continue
        offered = known.get(question, {}).get("options", [])
        selected = [s for s in (item.get("selected") or []) if s in offered]
        if not known.get(question, {}).get("multiple"):
            selected = selected[:1]
        note = (item.get("answer") or "").strip()
        answer = "; ".join(selected) + (f" — {note}" if selected and note else note)
        if answer:
            seen.add(question)
            result.append({"question": question, "answer": answer, "selected": selected, "note": note})
    return result


def save_drafts(db: Session, run: WorkflowRun, answers: list[dict]) -> None:
    drafts = {a["question"]: {"answer": a["answer"], "selected": a["selected"], "note": a["note"]} for a in answers}
    run.state_snapshot = {**run.state_snapshot, "draft_answers": drafts}
    db.commit()


def promote(run: WorkflowRun, actor: str, answers: list[dict] | None = None) -> None:
    """Move the drafts (or the given answers) into the run's answer history. Called on every decision."""
    stamp = datetime.now(timezone.utc).isoformat()
    merged = {a["question"]: a for a in history(run)}
    if answers is None:
        answers = [{"question": q, **_draft(v)} for q, v in (run.state_snapshot.get("draft_answers") or {}).items()]
    for a in answers:
        if a.get("answer"):
            merged[a["question"]] = {**a, "answered_by": actor, "answered_at": stamp, "run_id": str(run.id)}
    run.state_snapshot = {**run.state_snapshot, "answers": list(merged.values())}


def answer_and_continue(db: Session, approval: Approval, answers: list[dict], comment: str | None, actor: str,
                        save_only: bool = False) -> tuple[WorkflowRun, WorkflowRun | None]:
    """Save the answers on the run; unless `save_only`, request changes with them so the agents analyse again."""
    if approval.status != "pending":
        raise HTTPException(status_code=409, detail="This analysis has already been decided")
    run = db.get(WorkflowRun, approval.workflow_run_id)
    answered = clean(answers, questions_for(run))
    save_drafts(db, run, answered)
    if save_only:
        return run, None
    if not answered and not (comment or "").strip():
        raise HTTPException(status_code=422, detail="Answer at least one question (or add a comment)")
    promote(run, actor, answered)
    db.commit()
    feedback = as_feedback(answered, comment)
    if approval.approval_type == "PROJECT_INCEPTION":
        from app.services import inception
        new_run, _ = inception.decide(db, approval, "request_changes", feedback, actor)
    elif approval.approval_type == "REQUIREMENT_ANALYSIS":
        from app.services import analysis
        new_run = analysis.decide(db, approval, "request_changes", feedback, actor)
    else:
        raise HTTPException(status_code=409, detail="Questions can only be answered on an idea or requirement analysis")
    return run, new_run
