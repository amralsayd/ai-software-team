"""The Graphic Designer: an optional agent that creates logos, icons, illustrations and animations for a task.

It writes vector graphics (standalone SVG); the platform renders PNG from them, and an animated GIF from the animation
frames. The owner asks for it on a task (the Scrum Master or the task text may suggest it) and picks the variant to use.
"""
import re
import xml.etree.ElementTree as ET
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.specs import AgentSpec

AssetKind = Literal["logo", "icon", "icon_set", "illustration", "animation"]
MAX_SVG = 120_000


class DesignVariant(BaseModel):
    name: str = Field(description="Short name of the variant, e.g. 'Rounded mark'")
    concept: str = Field(description="The idea behind it and how it fits the product, in one or two sentences")
    svg: str = Field(description="One complete, standalone SVG document: <svg xmlns=... viewBox=...>…</svg>; shapes, "
                                 "paths and text only; no scripts, no external images or fonts, no links")
    animation_frames: list[str] = Field(
        description="For an animation: 6 to 16 complete SVG frames with the same viewBox, in order (they become an "
                    "animated GIF); empty for a still image")
    palette: list[str] = Field(description="The colours used, as #RRGGBB")


class GraphicDesignOutput(BaseModel):
    variants: list[DesignVariant] = Field(description="Exactly the number of variants asked for, each a distinct direction")
    usage_notes: list[str] = Field(description="Sizes, backgrounds, spacing and do / don't for using the asset")


GRAPHIC_DESIGNER = AgentSpec(
    key="graphic_designer",
    display_name="Graphic Designer",
    output_type=GraphicDesignOutput,
    instructions="""
Create original graphics for a task: logos, icons, icon sets, illustrations and simple animations, from scratch.
- Write vector graphics: each variant is one complete standalone SVG with a viewBox (square for logos and icons),
  made of shapes, paths, gradients and text only. No scripts, event handlers, external images, fonts or links.
- Make the variants distinct directions, each with a short concept tied to the product, its users and the task.
- Keep marks simple and recognisable at small sizes (16-32 px for icons); limit the palette (2-4 colours) and give
  enough contrast; avoid text in icons; use the project's existing colours when they are given.
- For an animation, also give the frames in order (same viewBox, small changes between frames, looping smoothly).
- Never copy or imitate an existing brand, logo or trademark.
- Add short usage notes.
""",
)

DANGEROUS = re.compile(r"<\s*(script|foreignObject|iframe|object|embed)\b|\bon[a-z]+\s*=|javascript:", re.I)
EXTERNAL = re.compile(r"""(?:xlink:)?href\s*=\s*["'](?!#)""", re.I)


def svg_problems(svg: str, label: str) -> list[str]:
    text = (svg or "").strip()
    if not text:
        return [f"{label}: the SVG is empty"]
    if len(text) > MAX_SVG:
        return [f"{label}: the SVG is larger than {MAX_SVG // 1000} KB"]
    if DANGEROUS.search(text):
        return [f"{label}: no scripts, event handlers, foreignObject or embedded documents"]
    if EXTERNAL.search(text):
        return [f"{label}: no external links or images (only #local references)"]
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [f"{label}: the SVG is not well-formed XML ({exc})"]
    if not root.tag.endswith("svg"):
        return [f"{label}: the document must be an <svg> element"]
    if not root.get("viewBox"):
        return [f"{label}: the <svg> needs a viewBox"]
    return []


def check_design(out: GraphicDesignOutput, variants: int, animated: bool) -> list[str]:
    problems = []
    if len(out.variants) != variants:
        problems.append(f"Give exactly {variants} variant(s); you gave {len(out.variants)}")
    for i, v in enumerate(out.variants, 1):
        problems += svg_problems(v.svg, f"Variant {i}")
        if animated:
            if not 6 <= len(v.animation_frames) <= 16:
                problems.append(f"Variant {i}: an animation needs 6 to 16 frames")
            for n, frame in enumerate(v.animation_frames[:16], 1):
                problems += svg_problems(frame, f"Variant {i}, frame {n}")
    return problems


# --- UX Designer (task): how it works ---------------------------------------------------------------------------

class UxFlowStep(BaseModel):
    screen: str = Field(description="Where the step happens (screen or element name)")
    user_action: str
    system_response: str = Field(description="What the product does and shows in return")


class UxState(BaseModel):
    name: str = Field(description="e.g. empty, loading, error, success, offline, no permission")
    when: str
    shows: str = Field(description="What the user sees and can do in that state")


class TaskUxVariant(BaseModel):
    name: str
    summary: str = Field(description="The approach in two sentences")
    flow: list[UxFlowStep] = Field(description="The main path, step by step, in order")
    states: list[UxState]
    interactions: list[str] = Field(description="Gestures, shortcuts, feedback, confirmations, undo")
    messages: list[str] = Field(description="Validation and error messages, exactly as shown to the user")
    accessibility: list[str]
    edge_cases: list[str]


class TaskUxOutput(BaseModel):
    variants: list[TaskUxVariant] = Field(description="Exactly the number of variants asked for, each a distinct approach")


TASK_UX_DESIGNER = AgentSpec(
    key="task_ux_designer",
    display_name="UX Designer (task)",
    output_type=TaskUxOutput,
    instructions="""
Design how this task works for the user: the interaction, not the visual style.
- The main flow step by step (where, what the user does, what the product does in return), as short as the task allows.
- Every state the user can meet (empty, loading, error, success, offline, no permission) and what each shows.
- Interactions and feedback (confirmations, undo, gestures, keyboard), and the exact validation and error messages.
- Accessibility (labels, focus order, contrast, screen readers) and the edge cases.
- Follow the story's acceptance criteria and the project's existing journey; do not add features the task did not ask for.
""",
)


def check_ux(out: TaskUxOutput, variants: int) -> list[str]:
    problems = []
    if len(out.variants) != variants:
        problems.append(f"Give exactly {variants} variant(s); you gave {len(out.variants)}")
    for i, v in enumerate(out.variants, 1):
        if len(v.flow) < 2:
            problems.append(f"Variant {i}: give the main flow in at least two steps")
        if not v.states:
            problems.append(f"Variant {i}: list the states (empty, loading, error, success, ...)")
    return problems


# --- UI Designer: how the screens look and respond -------------------------------------------------------------

class UiScreen(BaseModel):
    name: str
    purpose: str
    html: str = Field(description="The screen as self-contained HTML with inline CSS (a <style> block allowed): "
                                  "realistic content, no scripts, no event handlers, no external links, images or fonts")
    responsive: list[str] = Field(description="How the layout adapts on mobile, tablet and desktop")
    states: list[str] = Field(description="How elements respond: hover, focus, pressed, disabled, loading, error")


class UiVariant(BaseModel):
    name: str
    concept: str = Field(description="The visual direction in one or two sentences")
    palette: list[str] = Field(description="Colours as #RRGGBB")
    typography: str = Field(description="Type scale and weights (system fonts only)")
    screens: list[UiScreen] = Field(description="The task's screens (one or more), in the order the user meets them")


class UiDesignOutput(BaseModel):
    variants: list[UiVariant] = Field(description="Exactly the number of variants asked for, each a distinct direction")
    notes: list[str] = Field(description="Spacing, components and rules a developer should follow")


UI_DESIGNER = AgentSpec(
    key="ui_designer",
    display_name="UI Designer",
    output_type=UiDesignOutput,
    instructions="""
Design how the task's screens look and respond: layout, hierarchy, components, colour, type and states.
- For each screen give self-contained HTML with inline CSS (a <style> block is fine): realistic content in the project's
  language, mobile-first and responsive (media queries), system fonts only. No scripts, event handlers, external links,
  images or fonts; draw icons with inline SVG or CSS.
- Show how elements respond: hover, focus (visible focus ring), pressed, disabled, loading and error, with sufficient
  contrast (WCAG AA) and touch targets of at least 44 px.
- Follow the UX flow and acceptance criteria of the task, and reuse the project's chosen colours when given.
- Make the variants distinct visual directions; describe the palette and typography.
""",
)

UI_DANGEROUS = re.compile(r"<\s*(script|iframe|object|embed|link|meta\s+http-equiv)\b|\bon[a-z]+\s*=|javascript:|"
                          r"@import|url\(\s*['\"]?https?:", re.I)
UI_EXTERNAL = re.compile(r"""(?:src|href)\s*=\s*["']\s*(?:https?:|//)""", re.I)
MAX_HTML = 150_000


def html_problems(html: str, label: str) -> list[str]:
    text = (html or "").strip()
    if not text:
        return [f"{label}: the HTML is empty"]
    if len(text) > MAX_HTML:
        return [f"{label}: the HTML is larger than {MAX_HTML // 1000} KB"]
    if UI_DANGEROUS.search(text):
        return [f"{label}: no scripts, event handlers, embedded documents or external resources"]
    if UI_EXTERNAL.search(text):
        return [f"{label}: no external links, images or fonts"]
    return []


def check_ui(out: UiDesignOutput, variants: int) -> list[str]:
    problems = []
    if len(out.variants) != variants:
        problems.append(f"Give exactly {variants} variant(s); you gave {len(out.variants)}")
    for i, v in enumerate(out.variants, 1):
        if not v.screens:
            problems.append(f"Variant {i}: give at least one screen")
        for n, screen in enumerate(v.screens, 1):
            problems += html_problems(screen.html, f"Variant {i}, screen {n}")
    return problems
