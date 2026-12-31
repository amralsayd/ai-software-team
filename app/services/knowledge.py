"""Domain glossary and trace links: how requirements, backlog items and concepts connect.

Concepts come from the agents (Product Owner, Business Analyst). The system then links every
concept to each requirement, feature, story and task whose text mentions it, so items from
different requirements become connected through the concepts they share.
"""
import re
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.backlog import Concept, TraceLink


def normalize(name: str) -> str:
    words = re.sub(r"[^\w\s-]", " ", name.lower()).split()
    if words and len(words[-1]) > 3 and words[-1].endswith("s") and not words[-1].endswith("ss"):
        words[-1] = words[-1][:-1]  # simple singular form: "exam attempts" -> "exam attempt"
    return " ".join(words)[:120]


def mention_pattern(concept: Concept) -> re.Pattern:
    words = [re.escape(w) for w in concept.normalized_name.split()]
    body = r"[\s-]+".join(words)
    return re.compile(rf"\b{body}(?:s|es)?\b", re.IGNORECASE)


def upsert_concepts(db: Session, project_id: uuid.UUID, drafts) -> list[Concept]:
    concepts = []
    for draft in drafts:
        normalized = normalize(draft.name)
        if not normalized:
            continue
        concept = db.scalar(select(Concept).where(Concept.project_id == project_id,
                                                  Concept.normalized_name == normalized))
        if concept is None:
            concept = Concept(project_id=project_id, name=draft.name.strip()[:120], normalized_name=normalized,
                              definition=draft.definition.strip())
            db.add(concept)
            db.flush()
        elif not concept.definition and draft.definition:
            concept.definition = draft.definition.strip()
        if concept not in concepts:
            concepts.append(concept)
    return concepts


def add_link(db: Session, *, project_id: uuid.UUID, source_type: str, source_id: uuid.UUID, target_type: str,
             target_id: uuid.UUID, relation: str, rationale: str = "", created_by: str) -> None:
    db.execute(insert(TraceLink).values(
        id=uuid.uuid4(), project_id=project_id, source_type=source_type, source_id=source_id,
        target_type=target_type, target_id=target_id, relation=relation, rationale=rationale,
        created_by=created_by).on_conflict_do_nothing(constraint="uq_trace_links_edge"))


def link_mentions(db: Session, project_id: uuid.UUID, items: list[tuple[str, uuid.UUID, str]], created_by: str) -> int:
    """Link every project concept to the items (type, id, text) whose text mentions it."""
    concepts = db.scalars(select(Concept).where(Concept.project_id == project_id)).all()
    count = 0
    for concept in concepts:
        pattern = mention_pattern(concept)
        for item_type, item_id, text in items:
            if pattern.search(text):
                add_link(db, project_id=project_id, source_type="concept", source_id=concept.id,
                         target_type=item_type, target_id=item_id, relation="mentions", created_by=created_by)
                count += 1
    return count
