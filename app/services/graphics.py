"""Design for tasks: three optional roles, each turned on per project and run only when the owner asks.

    graphic_designer   logos, icons, illustrations, animations: SVG, with PNG and animated GIF rendered from it
    task_ux_designer   how the task works: flow, states, interactions, messages, accessibility (Markdown + flow SVG)
    ui_designer        how its screens look and respond: self-contained HTML/CSS mockups, responsive, with states

The platform suggests roles from the task's type and text (and the Scrum Master's needs_graphics); the owner asks one
role, or all the suggested ones. The owner selects the result to use (one per role and task); it is copied into the
task's repository folder when a developer works on the task.

A task is *suggested* for it when the Scrum Master marked it (needs_graphics) or its text asks for such graphics; the
owner decides: nothing runs until they ask, choosing the kind, the formats (SVG, PNG, animated GIF), the number of
variants and notes. The agent writes SVG; the platform renders PNG, and an animated GIF from the animation frames. The
owner selects the variant to use: it is copied into the task's repository folder when a developer works on the task.

Files: <workspace>/.design-assets/<project>/<task>/<run>/<n>-<name>.{svg,png,gif}
"""
import io
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.design_specs import (GRAPHIC_DESIGNER, TASK_UX_DESIGNER, UI_DESIGNER, check_design, check_ui,
                                     check_ux)
from app.agents.runner import AgentFailed, run_agent
from app.db.session import SessionLocal
from app.llm.catalog import ModelSelection
from app.models.backlog import Task
from app.models.design import DesignAsset
from app.models.project import Project, Requirement
from app.models.workflow import WorkflowRun
from app.services import console, stopping
from app.services.audit import record_audit
from app.services.workspace import workspace_root

logger = logging.getLogger(__name__)
WORKFLOW_TYPE = "graphic_design"
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="design")
KINDS = ("logo", "icon", "icon_set", "illustration", "animation")
FORMATS = ("svg", "png", "gif")
PNG_SIZE = {"logo": 512, "icon": 256, "icon_set": 512, "illustration": 1024, "animation": 256}
KEYWORDS = re.compile(r"\b(logo|logos|icon|icons|favicon|illustration|illustrations|mascot|emblem|splash|animation|"
                      r"animated|gif|lottie)\b|شعار|لوجو|أيقون|ايقون|رسم توضيحي|رسوم توضيحية|رسوم متحركة|صورة متحركة",
                      re.I)


ROLES = {
    "graphic_designer": {"spec": GRAPHIC_DESIGNER, "label": "Graphic Designer", "formats": ("svg", "png", "gif")},
    "task_ux_designer": {"spec": TASK_UX_DESIGNER, "label": "UX Designer (task)", "formats": ("md", "svg")},
    "ui_designer": {"spec": UI_DESIGNER, "label": "UI Designer", "formats": ("html",)},
}
UX_WORDS = re.compile(r"\b(flow|journey|onboarding|wizard|checkout|sign[- ]?up|sign[- ]?in|login|form|interaction|"
                      r"navigation|search|filter|empty state|error state)\b|تجربة|رحلة|تدفق|تسجيل|نموذج|بحث|تنقل", re.I)
UI_WORDS = re.compile(r"\b(screen|screens|page|pages|ui|layout|dashboard|component|components|card|modal|dialog|"
                      r"theme|style|responsive|mobile)\b|شاشة|شاشات|صفحة|صفحات|واجهة|تصميم|لوحة", re.I)


def enabled(project: Project, role: str = "graphic_designer") -> bool:
    return bool((project.analysis_options or {}).get(role))


def suggestions(task: Task) -> dict[str, dict]:
    """For each design role: whether the task may need it, and why (from its type, its text and the Scrum Master)."""
    text = f"{task.title} {task.description}"
    ux = UX_WORDS.search(text)
    ui = UI_WORDS.search(text)
    return {
        "graphic_designer": suggestion(task),
        "task_ux_designer": ({"suggested": True, "by": "task_type", "reason": "A UX task"} if task.type == "ux" else
                             {"suggested": True, "by": "task_text", "reason": f"The task mentions “{ux.group(0)}”"} if ux else
                             {"suggested": False, "by": None, "reason": None}),
        "ui_designer": ({"suggested": True, "by": "task_type", "reason": f"A {task.type} task: it has screens"}
                        if task.type in ("frontend", "ux") else
                        {"suggested": True, "by": "task_text", "reason": f"The task mentions “{ui.group(0)}”"} if ui else
                        {"suggested": False, "by": None, "reason": None}),
    }


def suggestion(task: Task) -> dict:
    """Why a task may need the Graphic Designer (a suggestion only: the owner decides)."""
    if task.needs_graphics:
        return {"suggested": True, "by": "scrum_master",
                "reason": "The Scrum Master marked this task as needing graphics created from scratch"}
    match = KEYWORDS.search(f"{task.title} {task.description}")
    if match:
        return {"suggested": True, "by": "task_text", "reason": f"The task mentions “{match.group(0)}”"}
    return {"suggested": False, "by": None, "reason": None}


def _dir(task: Task, run_id: uuid.UUID) -> Path:
    return workspace_root() / ".design-assets" / str(task.project_id) / task.key / str(run_id)[:8]


def asset_path(asset: DesignAsset, fmt: str) -> Path:
    rel = (asset.files or {}).get(fmt)
    if not rel:
        raise FileNotFoundError(fmt)
    path = (workspace_root() / rel).resolve()
    if workspace_root().resolve() not in path.parents:
        raise FileNotFoundError(fmt)
    return path


# --- asking for graphics -----------------------------------------------------------------------------------------

MAX_CONTEXT = 60_000


def _request(db: Session, task: Task, actor: str, kind: str, formats: list[str], variants: int, notes: str,
             models: ModelSelection | None, base: DesignAsset | None, feedback: str, role: str, devices: str) -> dict:
    """The state of a design run: what the role is asked (checked), shared by the preview and the run."""
    project = db.get(Project, task.project_id)
    if role not in ROLES:
        raise HTTPException(status_code=422, detail=f"role must be one of {', '.join(ROLES)}")
    label = ROLES[role]["label"]
    if not enabled(project, role):
        raise HTTPException(status_code=409, detail=f"The {label} is off for this project: turn it on in Analysis settings")
    if role == "graphic_designer":
        if kind not in KINDS:
            raise HTTPException(status_code=422, detail=f"kind must be one of {', '.join(KINDS)}")
        formats = [f for f in dict.fromkeys(formats) if f in FORMATS] or ["svg", "png"]
        if "svg" not in formats:
            formats.insert(0, "svg")  # SVG is the source the other formats are rendered from
    else:
        kind, formats = ("flow" if role == "task_ux_designer" else "screens"), list(ROLES[role]["formats"])
    animated = role == "graphic_designer" and (kind == "animation" or "gif" in formats)
    return {"task_id": str(task.id), "task_key": task.key, "actor": actor, "kind": kind, "role": role, "devices": devices,
            "formats": formats, "variants": variants, "animated": animated, "notes": notes or "", "outputs": {},
            "warnings": {}, "base_asset_id": str(base.id) if base else None, "base_name": base.name if base else None,
            "feedback": feedback or "", "models": (models or ModelSelection()).model_dump(mode="json")}


def preview(db: Session, task: Task, actor: str, kind: str, formats: list[str], variants: int, notes: str,
            models: ModelSelection | None = None, base: DesignAsset | None = None, feedback: str = "",
            role: str = "graphic_designer", devices: str = "both") -> dict:
    """What the role would receive, without running it: its instructions and the context (which the owner may edit
    and send back as `context_override`)."""
    from app.llm.catalog import default_choice
    state = _request(db, task, actor, kind, formats, variants, notes, models, base, feedback, role, devices)
    spec = ROLES[role]["spec"]
    choice = ModelSelection.model_validate(state["models"]).choice_for(role) or default_choice(role)
    return {"role": role, "agent": spec.display_name, "model": {"provider": choice.provider, "model": choice.model,
                                                               "effort": choice.effort},
            "system_prompt": spec.system_prompt, "user_message": build_context(db, task, state),
            "request": {k: state[k] for k in ("kind", "formats", "variants", "notes", "devices", "base_name", "feedback")},
            "max_characters": MAX_CONTEXT}


def start(db: Session, task: Task, actor: str, kind: str, formats: list[str], variants: int, notes: str,
          models: ModelSelection | None = None, base: DesignAsset | None = None, feedback: str = "",
          role: str = "graphic_designer", devices: str = "both", context_override: str | None = None) -> WorkflowRun:
    """Ask a design role for new variants; with `base`, revise that design (kept where it works) following `feedback`.
    `context_override`: the context as the owner edited it after the preview (used instead of the built one)."""
    project = db.get(Project, task.project_id)
    state = _request(db, task, actor, kind, formats, variants, notes, models, base, feedback, role, devices)
    label = ROLES[role]["label"]
    if context_override is not None:
        if not context_override.strip():
            raise HTTPException(status_code=422, detail="The edited inputs are empty")
        if len(context_override) > MAX_CONTEXT:
            raise HTTPException(status_code=422, detail=f"The edited inputs are longer than {MAX_CONTEXT} characters")
        state["context_override"] = context_override
    busy = db.scalar(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                               WorkflowRun.status.in_(("queued", "running")),
                                               WorkflowRun.state_snapshot["task_id"].as_string() == str(task.id),
                                               WorkflowRun.state_snapshot["role"].as_string() == role))
    if busy is not None:
        raise HTTPException(status_code=409, detail=f"The {label} is already working on this task")
    blocker = _active_upstream(db, task, role)
    if blocker is not None:  # an earlier role is still working: wait for its result, then start on it
        state["waiting_for"] = {"workflow_run_id": str(blocker.id), "role": blocker.state_snapshot.get("role")}
    run = WorkflowRun(project_id=project.id, workflow_type=WORKFLOW_TYPE, status="queued", current_step=role,
                      state_snapshot=state)
    db.add(run)
    db.flush()
    record_audit(db, actor=actor, action="graphics.requested", entity_type="task", entity_id=task.id,
                 project_id=project.id, after={"workflow_run_id": str(run.id), "role": role, "kind": state["kind"],
                                               "formats": state["formats"], "variants": variants,
                                               "edited_inputs": context_override is not None})
    db.commit()
    if blocker is not None:
        console.write(run.id, "info", f"Waiting for the {ROLES[blocker.state_snapshot['role']]['label']} to finish on "
                                      f"{task.key}; this run starts from its result", role)
    else:
        _executor.submit(run_pipeline, run.id)
    return run


RETRYABLE = ("failed", "cancelled", "stopped")


def retry(db: Session, run: WorkflowRun, actor: str) -> WorkflowRun:
    """Ask again exactly what a failed or stopped run asked: the same role, request, models, edited inputs and the
    design it was improving (when it still exists)."""
    if run.workflow_type != WORKFLOW_TYPE:
        raise HTTPException(status_code=404, detail="Design run not found")
    if run.status not in RETRYABLE:
        raise HTTPException(status_code=409, detail="Only a failed or stopped design run can be retried")
    s = run.state_snapshot
    task = db.get(Task, uuid.UUID(s["task_id"]))
    if task is None:
        raise HTTPException(status_code=404, detail="The task no longer exists")
    base = db.get(DesignAsset, uuid.UUID(s["base_asset_id"])) if s.get("base_asset_id") else None
    models = ModelSelection.model_validate(s.get("models") or {})
    new = start(db, task, actor, s.get("kind", "logo"), list(s.get("formats") or ["svg"]), int(s.get("variants") or 1),
                s.get("notes", ""), models, base=base, feedback=s.get("feedback", ""), role=s.get("role", "graphic_designer"),
                devices=s.get("devices", "both"), context_override=s.get("context_override"))
    new.state_snapshot = {**new.state_snapshot, "retry_of": str(run.id)}
    db.commit()
    console.write(new.id, "info", f"Retry of the run of {run.created_at:%Y-%m-%d %H:%M} that ended with: "
                                  f"{(s.get('error') or run.status)[:200]}", s.get("role"))
    return new


def build_context(db: Session, task: Task, state: dict) -> str:
    from app.i18n import language_line
    project = db.get(Project, task.project_id)
    story = task.story
    requirement = db.get(Requirement, story.feature.requirement_id)
    brief = project.brief or {}
    palettes = sorted({c for a in db.scalars(select(DesignAsset).where(DesignAsset.project_id == project.id,
                                                                        DesignAsset.status == "selected")).all()
                       for c in a.palette})
    lines = [f"# Project: {project.name}", project.description or "",
             f"Target users: {brief.get('target_users') or '(not given)'}", "",
             f"# Requirement {requirement.key}: {requirement.title}",
             f"# Story {story.key}: {story.title}. As {story.as_a}, I want {story.i_want}, so that {story.so_that}.",
             f"# Task {task.key}: {task.title}", task.description or "",
             "Acceptance criteria:" + "".join(f"\n- {c}" for c in task.acceptance_criteria or []), "",
             "# What to create"]
    role = state.get("role", "graphic_designer")
    if role == "graphic_designer":
        lines += [f"Kind: {state['kind'].replace('_', ' ')}", f"Variants: {state['variants']}",
                  f"Animated: {'yes (give the animation frames)' if state['animated'] else 'no'}",
                  f"Formats the owner wants: {', '.join(state['formats'])} (you write SVG; PNG and GIF are rendered from it)"]
    elif role == "task_ux_designer":
        lines += [f"How this task works for the user: flow, states, interactions, messages. Variants: {state['variants']}"]
    else:
        lines += [f"How this task's screens look and respond. Variants: {state['variants']}",
                  f"Devices: {state.get('devices', 'both').replace('both', 'mobile and desktop')}"]
    for up in upstream(db, task, role):
        a, label = up["asset"], ROLES[up["role"]]["label"]
        status = "chosen by the owner" if up["chosen"] else "latest result, not chosen yet"
        if up["role"] == "graphic_designer":
            lines += ["", f"# The graphics for this task from the {label} ({status}): “{a.name}”",
                      f"{a.concept} · colours {', '.join(a.palette) or '–'} · {a.kind.replace('_', ' ')}",
                      "Use them as they are where they belong (header, splash, buttons, empty states); do not redraw them.",
                      "```svg", _read_file(a, "svg")[:8000], "```"]
        elif up["role"] == "task_ux_designer":
            lines += ["", f"# The UX for this task from the {label} ({status}): design the screens for this flow and "
                          "these states", _read_file(a, "md")[:12000]]
    from app.services import task_inputs, task_outputs
    linked = task_inputs.context_lines(db, task)
    if linked:
        lines += ["", "# Attachments from other tasks that the owner linked to this task (use them as they are; "
                      "build on them, do not redraw them)", *linked]
    deps = task_outputs.for_dependents(db, task)
    if deps:
        lines += ["", "# What the tasks this one depends on produced (build on it; keep it consistent)",
                  *task_outputs.context_lines(deps)]
    if palettes:
        lines.append(f"Colours already chosen in this project (keep the identity consistent): {', '.join(palettes[:8])}")
    if state.get("notes"):
        lines += ["", "# Notes from the owner (follow them)", state["notes"]]
    base = db.get(DesignAsset, uuid.UUID(state["base_asset_id"])) if state.get("base_asset_id") else None
    if base is not None:
        fmt = {"graphic_designer": "svg", "task_ux_designer": "md", "ui_designer": "html"}[role]
        lines += ["", f"# Improve this existing design: “{base.name}” ({base.concept})",
                  "Keep what works, apply every change the owner asks for, and give each variant as a revision of it "
                  "(same kind and size), not a new direction.", f"```{fmt}", _read_file(base, fmt)[:40000], "```"]
        if state.get("feedback"):
            lines += ["", "# What the owner wants changed (apply all of it)", state["feedback"]]
    return language_line(project.language) + "\n".join(lines) + "\n\nProduce your output now."


def _read_file(asset: DesignAsset, fmt: str) -> str:
    try:
        return asset_path(asset, fmt).read_text(encoding="utf-8")
    except (FileNotFoundError, UnicodeDecodeError):
        return ""


ROLE_ORDER = ["graphic_designer", "task_ux_designer", "ui_designer"]  # each role builds on the ones before it


def upstream(db: Session, task: Task, role: str) -> list[dict]:
    """The earlier roles' results for this task: the chosen design, else the first variant of the latest finished run."""
    result = []
    for earlier in ROLE_ORDER[:ROLE_ORDER.index(role)]:
        chosen = _chosen(db, task, earlier)
        if chosen is not None:
            result.append({"role": earlier, "asset": chosen, "chosen": True})
            continue
        latest = db.scalar(select(DesignAsset).where(DesignAsset.task_id == task.id, DesignAsset.role == earlier,
                                                     DesignAsset.status == "proposed")
                           .order_by(DesignAsset.created_at.desc(), DesignAsset.variant))
        if latest is not None:
            result.append({"role": earlier, "asset": latest, "chosen": False})
    return result


def _active_upstream(db: Session, task: Task, role: str) -> WorkflowRun | None:
    """An earlier role still working on this task: the later role waits for it."""
    earlier = ROLE_ORDER[:ROLE_ORDER.index(role)]
    if not earlier:
        return None
    runs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                                WorkflowRun.status.in_(("queued", "running")),
                                                WorkflowRun.state_snapshot["task_id"].as_string() == str(task.id))
                      .order_by(WorkflowRun.created_at.desc())).all()
    return next((r for r in runs if r.state_snapshot.get("role") in earlier), None)


def _chosen(db: Session, task: Task, role: str) -> DesignAsset | None:
    return db.scalar(select(DesignAsset).where(DesignAsset.task_id == task.id, DesignAsset.role == role,
                                               DesignAsset.status == "selected"))


def run_pipeline(run_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        run = db.get(WorkflowRun, run_id)
        task = db.get(Task, uuid.UUID(run.state_snapshot["task_id"]))
        try:
            run.status = "running"
            db.commit()
            state = run.state_snapshot
            role = state.get("role", "graphic_designer")
            spec = ROLES[role]["spec"]
            console.write(run.id, "info", f"{spec.display_name}: {state['variants']} {state['kind'].replace('_', ' ')} "
                                          f"variant(s) for {task.key} · formats {', '.join(state['formats'])}"
                                          + (f" · improving “{state['base_name']}”" if state.get("base_name") else ""),
                          role)
            models = ModelSelection.model_validate(state.get("models") or {})
            stopping.check(run.id, role)
            validate = {"graphic_designer": lambda out: check_design(out, state["variants"], state["animated"]),
                        "task_ux_designer": lambda out: check_ux(out, state["variants"]),
                        "ui_designer": lambda out: check_ui(out, state["variants"])}[role]
            output, warnings = run_agent(db, spec, project_id=task.project_id, workflow_run_id=run.id,
                                         user_message=state.get("context_override") or build_context(db, task, state),
                                         validate=validate, choice=models.choice_for(role), use_skills=False)
            stopping.check(run.id, role)
            blocking = [w for w in warnings if any(m in w for m in ("not well-formed", "no scripts", "external", "empty",
                                                                    "at least one screen"))]
            if blocking:
                raise AgentFailed(role, "; ".join(blocking))
            run.state_snapshot = {**state, "outputs": {role: output.model_dump(mode="json")}, "warnings": {role: warnings}}
            db.commit()
            made = {"graphic_designer": _save, "task_ux_designer": _save_ux, "ui_designer": _save_ui}[role](db, run, task, output)
            run.status, run.current_step = "completed", "done"
            db.commit()
            console.write(run.id, "ok", f"{made} variant(s) ready: choose the one to use", role)
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the run
            db.rollback()
            if isinstance(exc, stopping.Stopped):
                message = "Stopped"
            elif isinstance(exc, AgentFailed):
                message = f"{exc.agent_key} failed: {exc.message}"
            else:
                logger.exception("Graphic design %s failed", run_id)
                message = f"Unexpected error while making the graphics: {exc}"
            run = db.get(WorkflowRun, run_id)
            message = stopping.stopped_message(db, run, exc, message) or message
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": message}
            db.commit()
            console.write(run_id, "error", message, run.state_snapshot.get("role", "graphic_designer"))
    _release(run_id)


def _release(run_id: uuid.UUID) -> None:
    """Start the later roles that were waiting for this run (whatever its outcome: they use what exists)."""
    with SessionLocal() as db:
        waiting = db.scalars(select(WorkflowRun).where(
            WorkflowRun.workflow_type == WORKFLOW_TYPE, WorkflowRun.status == "queued",
            WorkflowRun.state_snapshot["waiting_for"]["workflow_run_id"].as_string() == str(run_id))).all()
        for run in waiting:
            run.state_snapshot = {**run.state_snapshot, "waited_for": run.state_snapshot.get("waiting_for"), "waiting_for": None}
        db.commit()
        ids = [r.id for r in waiting]
    for rid in ids:
        console.write(rid, "info", "The earlier role finished: starting", None)
        _executor.submit(run_pipeline, rid)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "variant"


def render_png(svg: str, width: int) -> bytes:
    import cairosvg
    return cairosvg.svg2png(bytestring=svg.encode(), output_width=width, unsafe=False)


def render_gif(frames: list[str], width: int, frame_ms: int = 110) -> bytes:
    from PIL import Image
    images = []
    for frame in frames:  # GIF has no partial transparency: each frame goes on a white background
        rgba = Image.open(io.BytesIO(render_png(frame, width))).convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.split()[3])
        images.append(flat.convert("P", palette=Image.Palette.ADAPTIVE, colors=255))
    out = io.BytesIO()
    images[0].save(out, format="GIF", save_all=True, append_images=images[1:], duration=frame_ms, loop=0,
                   disposal=1, optimize=False)
    return out.getvalue()


def _save(db: Session, run: WorkflowRun, task: Task, output) -> int:
    state = run.state_snapshot
    folder = _dir(task, run.id)
    folder.mkdir(parents=True, exist_ok=True)
    root = workspace_root()
    width = PNG_SIZE.get(state["kind"], 512)
    for n, variant in enumerate(output.variants, 1):
        base = folder / f"{n}-{_slug(variant.name)}"
        files = {}
        svg = variant.svg.strip()
        base.with_suffix(".svg").write_text(svg, encoding="utf-8")
        files["svg"] = str(base.with_suffix(".svg").relative_to(root))
        try:
            if "png" in state["formats"]:
                base.with_suffix(".png").write_bytes(render_png(svg, width))
                files["png"] = str(base.with_suffix(".png").relative_to(root))
            if "gif" in state["formats"] and variant.animation_frames:
                base.with_suffix(".gif").write_bytes(render_gif(variant.animation_frames, min(width, 320)))
                files["gif"] = str(base.with_suffix(".gif").relative_to(root))
        except Exception as exc:  # noqa: BLE001 - the SVG is still usable
            console.write(run.id, "warn", f"Variant {n}: could not render PNG/GIF ({exc}); the SVG is kept",
                          "graphic_designer")
        db.add(DesignAsset(project_id=task.project_id, task_id=task.id, workflow_run_id=run.id, variant=n,
                           kind=state["kind"], name=variant.name[:200], concept=variant.concept,
                           palette=variant.palette[:8], files=files, status="proposed"))
        console.write(run.id, "info", f"Variant {n} “{variant.name}”: {', '.join(files)}", "graphic_designer")
    return len(output.variants)


def _ux_markdown(v) -> str:
    lines = [f"# {v.name}", "", v.summary, "", "## Flow"]
    lines += [f"{i}. **{s.screen}**: {s.user_action} → {s.system_response}" for i, s in enumerate(v.flow, 1)]
    lines += ["", "## States", *[f"- **{s.name}** ({s.when}): {s.shows}" for s in v.states]]
    for title, items in (("Interactions", v.interactions), ("Messages", v.messages), ("Accessibility", v.accessibility),
                         ("Edge cases", v.edge_cases)):
        if items:
            lines += ["", f"## {title}", *[f"- {i}" for i in items]]
    return "\n".join(lines) + "\n"


def _esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def flow_svg(v) -> str:
    """A simple flow diagram of the steps: one box per step, arrows between them."""
    width, box_h, gap = 520, 64, 26
    height = len(v.flow) * (box_h + gap) + 20
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
             f'font-family="DejaVu Sans, Arial, sans-serif"><rect width="100%" height="100%" fill="#ffffff"/>']
    for i, step in enumerate(v.flow):
        y = 10 + i * (box_h + gap)
        parts.append(f'<rect x="10" y="{y}" width="{width - 20}" height="{box_h}" rx="10" fill="#eff6ff" stroke="#2563eb"/>'
                     f'<text x="24" y="{y + 24}" font-size="14" font-weight="700" fill="#1e3a8a">{i + 1}. {_esc(step.screen[:60])}</text>'
                     f'<text x="24" y="{y + 46}" font-size="12" fill="#334155">{_esc(step.user_action[:80])}</text>')
        if i < len(v.flow) - 1:
            parts.append(f'<path d="M{width / 2} {y + box_h} V{y + box_h + gap - 4}" stroke="#2563eb" stroke-width="2"/>'
                         f'<path d="M{width / 2 - 5} {y + box_h + gap - 9} L{width / 2} {y + box_h + gap - 3} '
                         f'L{width / 2 + 5} {y + box_h + gap - 9}" fill="none" stroke="#2563eb" stroke-width="2"/>')
    return "".join(parts) + "</svg>"


def _save_ux(db: Session, run: WorkflowRun, task: Task, output) -> int:
    folder = _dir(task, run.id)
    folder.mkdir(parents=True, exist_ok=True)
    root = workspace_root()
    for n, v in enumerate(output.variants, 1):
        base = folder / f"ux-{n}-{_slug(v.name)}"
        base.with_suffix(".md").write_text(_ux_markdown(v), encoding="utf-8")
        base.with_suffix(".svg").write_text(flow_svg(v), encoding="utf-8")
        files = {"md": str(base.with_suffix(".md").relative_to(root)), "svg": str(base.with_suffix(".svg").relative_to(root))}
        db.add(DesignAsset(project_id=task.project_id, task_id=task.id, workflow_run_id=run.id, role="task_ux_designer",
                           variant=n, kind="flow", name=v.name[:200], concept=v.summary, palette=[], files=files,
                           status="proposed"))
        console.write(run.id, "info", f"Variant {n} “{v.name}”: {len(v.flow)} steps, {len(v.states)} states", "task_ux_designer")
    return len(output.variants)


UI_PAGE = """<!doctype html><html lang="{lang}" dir="{dir}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>body{{margin:0;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}}.ui-screen{{border-bottom:8px solid #e5e7eb}}
.ui-label{{font:600 12px system-ui;color:#64748b;padding:6px 10px;background:#f8fafc}}</style></head><body>
{screens}</body></html>"""


def _save_ui(db: Session, run: WorkflowRun, task: Task, output) -> int:
    project = db.get(Project, task.project_id)
    folder = _dir(task, run.id)
    folder.mkdir(parents=True, exist_ok=True)
    root = workspace_root()
    for n, v in enumerate(output.variants, 1):
        screens = "\n".join(f'<section class="ui-screen"><div class="ui-label">{_esc(s.name)}</div>{s.html}</section>'
                            for s in v.screens)
        page = UI_PAGE.format(lang=project.language, dir="rtl" if project.language == "ar" else "ltr",
                              title=_esc(v.name), screens=screens)
        path = folder / f"ui-{n}-{_slug(v.name)}.html"
        path.write_text(page, encoding="utf-8")
        notes = "\n".join([f"# {v.name}", "", v.concept, "", f"Typography: {v.typography}", ""]
                          + [f"## {s.name}\n{s.purpose}\n\nResponsive:\n" + "\n".join(f"- {r}" for r in s.responsive)
                             + "\n\nStates:\n" + "\n".join(f"- {r}" for r in s.states) + "\n" for s in v.screens])
        path.with_suffix(".md").write_text(notes, encoding="utf-8")
        files = {"html": str(path.relative_to(root)), "md": str(path.with_suffix(".md").relative_to(root))}
        asset = DesignAsset(project_id=task.project_id, task_id=task.id, workflow_run_id=run.id, role="ui_designer",
                            variant=n, kind="screens", name=v.name[:200], concept=v.concept, palette=v.palette[:8],
                            files=files, status="proposed")
        db.add(asset)
        console.write(run.id, "info", f"Variant {n} “{v.name}”: {len(v.screens)} screen(s)", "ui_designer")
        try:  # screenshots of the mockup (desktop and mobile PNG)
            from app.services import screenshots
            if made := screenshots.make_for(asset, root):
                console.write(run.id, "info", f"Variant {n}: screenshots {', '.join(made)}", "ui_designer")
        except Exception as exc:  # noqa: BLE001 - the HTML is still usable
            console.write(run.id, "warn", f"Variant {n}: could not take screenshots ({exc}); the HTML is kept", "ui_designer")
    return len(output.variants)


def recover_interrupted() -> int:
    with SessionLocal() as db:
        runs = db.scalars(select(WorkflowRun).where(WorkflowRun.workflow_type == WORKFLOW_TYPE,
                                                    WorkflowRun.status.in_(("queued", "running")))).all()
        for run in runs:
            run.status = "failed"
            run.state_snapshot = {**run.state_snapshot, "error": "Interrupted by a server restart; ask again"}
        db.commit()
        return len(runs)


# --- the owner chooses ---------------------------------------------------------------------------------------------

def select_asset(db: Session, asset: DesignAsset, actor: str) -> DesignAsset:
    """The owner's choice: this variant is used for the task; the task's other variants are not."""
    for other in db.scalars(select(DesignAsset).where(DesignAsset.task_id == asset.task_id,
                                                      DesignAsset.role == asset.role)).all():
        if other.id != asset.id and other.status in ("proposed", "selected"):
            other.status = "not_selected"
    asset.status, asset.decided_by, asset.decided_at = "selected", actor, datetime.now(timezone.utc)
    record_audit(db, actor=actor, action="graphics.selected", entity_type="design_asset", entity_id=asset.id,
                 project_id=asset.project_id, after={"task_id": str(asset.task_id), "name": asset.name})
    db.flush()
    _record(db, asset.task_id)
    return asset


def _delete_files(asset: DesignAsset) -> None:
    for fmt in list(asset.files or {}):
        try:
            asset_path(asset, fmt).unlink(missing_ok=True)
        except FileNotFoundError:
            pass


def remove_asset(db: Session, asset: DesignAsset, actor: str, force: bool = False) -> None:
    """Delete one variant and its files (a useless result). The chosen one only with `force`."""
    if asset.status == "selected" and not force:
        raise HTTPException(status_code=409, detail="This is the design chosen for the task; confirm to remove it too")
    _delete_files(asset)
    record_audit(db, actor=actor, action="graphics.variant_removed", entity_type="design_asset", entity_id=asset.id,
                 project_id=asset.project_id, before={"task_id": str(asset.task_id), "name": asset.name,
                                                      "role": asset.role, "status": asset.status})
    task_id = asset.task_id
    db.delete(asset)
    db.flush()
    _record(db, task_id)


def clear_run(db: Session, run: WorkflowRun, actor: str, force: bool = False) -> WorkflowRun:
    """Clear a design run's results: its variants and files are deleted and it leaves the list; the run itself stays
    (status cleared) for the history. A running one must be stopped first; the chosen design only with `force`."""
    if run.status in ("queued", "running"):
        raise HTTPException(status_code=409, detail="The agent is still working: stop it first")
    if run.status == "cleared":
        return run
    assets = db.scalars(select(DesignAsset).where(DesignAsset.workflow_run_id == run.id)).all()
    if any(a.status == "selected" for a in assets) and not force:
        raise HTTPException(status_code=409, detail="This run includes the design chosen for the task; confirm to clear it too")
    for asset in assets:
        _delete_files(asset)
        db.delete(asset)
    task = db.get(Task, uuid.UUID(run.state_snapshot["task_id"]))
    if task is not None:
        import shutil
        shutil.rmtree(_dir(task, run.id), ignore_errors=True)
    previous = run.status
    run.status, run.current_step = "cleared", "done"
    run.state_snapshot = {**run.state_snapshot, "cleared": {"by": actor, "at": datetime.now(timezone.utc).isoformat(),
                                                            "variants": len(assets), "status_before": previous}}
    record_audit(db, actor=actor, action="graphics.cleared", entity_type="task", entity_id=run.state_snapshot["task_id"],
                 project_id=run.project_id, after={"workflow_run_id": str(run.id), "variants": len(assets),
                                                   "role": run.state_snapshot.get("role")})
    db.flush()
    _record(db, uuid.UUID(run.state_snapshot["task_id"]))
    console.write(run.id, "info", f"Results cleared by {actor} ({len(assets)} variant(s) removed)",
                  run.state_snapshot.get("role", "graphic_designer"))
    return run


def unselect(db: Session, asset: DesignAsset, actor: str) -> DesignAsset:
    asset.status, asset.decided_by, asset.decided_at = "not_selected", actor, datetime.now(timezone.utc)
    record_audit(db, actor=actor, action="graphics.unselected", entity_type="design_asset", entity_id=asset.id,
                 project_id=asset.project_id, after={"task_id": str(asset.task_id)})
    db.flush()
    _record(db, asset.task_id)
    return asset


def _record(db: Session, task_id: uuid.UUID) -> None:
    """Update the task's recorded outputs (what its dependent tasks receive)."""
    from app.services import task_outputs
    task = db.get(Task, task_id)
    if task is not None:
        task_outputs.refresh(db, task, commit=False)
    db.commit()


def repo_path(task: Task, asset: DesignAsset, fmt: str) -> str:
    folder = {"graphic_designer": "", "task_ux_designer": "ux/", "ui_designer": "ui/"}.get(asset.role, "")
    return f"assets/design/{task.key}/{folder}{_slug(asset.name)}.{fmt}"


def selected(db: Session, task: Task) -> list[DesignAsset]:
    return list(db.scalars(select(DesignAsset).where(DesignAsset.task_id == task.id, DesignAsset.status == "selected")))


def inject(db: Session, task: Task, ws) -> list[str]:
    """Copy the owner's selected graphics into the task's worktree; returns the repository paths."""
    paths = []
    for asset in selected(db, task):
        for fmt in asset.files:
            try:
                data = asset_path(asset, fmt).read_bytes()
            except FileNotFoundError:
                continue
            path = repo_path(task, asset, fmt)
            ws.write_bytes(path, data)
            paths.append(path)
    return paths


def read(db: Session, asset: DesignAsset) -> dict:
    return {"id": asset.id, "role": asset.role, "variant": asset.variant, "kind": asset.kind, "name": asset.name,
            "concept": asset.concept,
            "palette": asset.palette, "formats": sorted(asset.files), "status": asset.status,
            "decided_by": asset.decided_by, "decided_at": asset.decided_at, "workflow_run_id": asset.workflow_run_id,
            "created_at": asset.created_at}
