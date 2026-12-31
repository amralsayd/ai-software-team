"""Automated accessibility (WCAG 2.2) and UX-spec checks on HTML, without a browser.

The checks a parser can decide for sure: language and direction, title, viewport, text alternatives, labels and
accessible names, heading structure, duplicate ids, positive tabindex, announced status messages, contrast of inline
colours, and whether the UX specification's microcopy appears. Each violation: rule, severity, WCAG criterion,
file, line, message. The UX Reviewer agent sees the report; high violations block the review.
"""
import re
from html.parser import HTMLParser

CONTROLS = {"input", "select", "textarea"}
NO_LABEL_TYPES = {"hidden", "submit", "button", "reset", "image"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
UI_SUFFIXES = (".html", ".htm")
NAMED_COLORS = {"white": (255, 255, 255), "black": (0, 0, 0), "red": (255, 0, 0), "gray": (128, 128, 128),
                "grey": (128, 128, 128), "silver": (192, 192, 192), "yellow": (255, 255, 0), "blue": (0, 0, 255),
                "green": (0, 128, 0), "orange": (255, 165, 0), "lightgray": (211, 211, 211), "lightgrey": (211, 211, 211)}


def _color(value: str):
    value = value.strip().lower()
    if value in NAMED_COLORS:
        return NAMED_COLORS[value]
    if m := re.fullmatch(r"#([0-9a-f]{3})", value):
        return tuple(int(c * 2, 16) for c in m.group(1))
    if m := re.fullmatch(r"#([0-9a-f]{6})", value):
        return tuple(int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4))
    if m := re.fullmatch(r"rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*[\d.]+)?\)", value):
        return tuple(int(x) for x in m.groups())
    return None


def contrast(a, b) -> float:
    def lum(rgb):
        parts = []
        for c in rgb:
            c = c / 255
            parts.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _style(attrs: dict) -> dict:
    return {k.strip().lower(): v.strip() for k, _, v in
            (part.partition(":") for part in (attrs.get("style") or "").split(";") if ":" in part)}


class _Scan(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.html_attrs, self.title, self.in_title, self.viewport = None, "", False, False
        self.ids, self.labels_for, self.controls, self.headings = {}, set(), [], []
        self.label_depth, self.named = 0, []  # (tag, attrs, line, text) for buttons and links
        self.open_named, self.live, self.text, self.issues_raw = [], False, [], []

    def handle_starttag(self, tag, attrs):
        attrs = {k: (v or "") for k, v in attrs}
        line = self.getpos()[0]
        if tag == "html":
            self.html_attrs = attrs
        if tag == "title":
            self.in_title = True
        if tag == "meta" and attrs.get("name", "").lower() == "viewport":
            self.viewport = True
        if "id" in attrs:
            self.ids.setdefault(attrs["id"], []).append(line)
        if tag == "label":
            self.label_depth += 1
            if attrs.get("for"):
                self.labels_for.add(attrs["for"])
        if tag in CONTROLS and attrs.get("type", "").lower() not in NO_LABEL_TYPES:
            self.controls.append((tag, attrs, line, self.label_depth > 0))
        if tag == "img" and "alt" not in attrs and attrs.get("role") not in ("presentation", "none"):
            self.issues_raw.append(("image-alt", line, f"<img src=\"{attrs.get('src', '')}\"> has no alt text"))
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append((int(tag[1]), line))
        if tag in ("button",) or (tag == "a" and "href" in attrs):
            self.open_named.append([tag, attrs, line, ""])
        if attrs.get("aria-live") or attrs.get("role") in ("status", "alert", "log"):
            self.live = True
        if attrs.get("tabindex", "").lstrip("-").isdigit() and int(attrs["tabindex"]) > 0:
            self.issues_raw.append(("tabindex-positive", line, f"<{tag}> has tabindex={attrs['tabindex']}"))
        style = _style(attrs)
        fg, bg = _color(style.get("color", "")), _color(style.get("background-color", style.get("background", "")))
        if fg and bg and contrast(fg, bg) < 4.5:
            self.issues_raw.append(("color-contrast", line, f"<{tag}> text contrast {contrast(fg, bg):.2f}:1 is below 4.5:1"))
        if tag in VOID and self.open_named and tag == "img" and attrs.get("alt"):
            self.open_named[-1][3] += attrs["alt"]

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag == "label":
            self.label_depth = max(0, self.label_depth - 1)
        if self.open_named and self.open_named[-1][0] == tag:
            self.named.append(tuple(self.open_named.pop()))

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.open_named:
            for item in self.open_named:
                item[3] += data
        self.text.append(data)


RULES = {  # rule: (severity, WCAG criterion)
    "html-lang": ("high", "3.1.1"), "html-dir": ("medium", "1.3.2"), "document-title": ("medium", "2.4.2"),
    "viewport": ("low", "1.4.10"), "image-alt": ("high", "1.1.1"), "label": ("high", "1.3.1, 4.1.2"),
    "button-name": ("high", "4.1.2"), "link-name": ("high", "2.4.4"), "page-has-h1": ("medium", "1.3.1"),
    "heading-order": ("medium", "1.3.1"), "duplicate-id": ("medium", "4.1.1"), "tabindex-positive": ("medium", "2.4.3"),
    "status-messages": ("medium", "4.1.3"), "color-contrast": ("high", "1.4.3"), "ux-microcopy": ("medium", "UX spec"),
}


def check_html(html: str, path: str, spec: dict | None = None, language: str = "en") -> list[dict]:
    scan = _Scan()
    scan.feed(html)
    scan.close()
    found = []

    def add(rule, line, message):
        severity, wcag = RULES[rule]
        found.append({"rule": rule, "severity": severity, "wcag": wcag, "file": path, "line": line, "message": message})

    attrs = scan.html_attrs or {}
    if not attrs.get("lang"):
        add("html-lang", 1, "The page does not declare its language (<html lang>)")
    elif attrs["lang"].lower().startswith(("ar", "he", "fa", "ur")) and attrs.get("dir", "").lower() != "rtl":
        add("html-dir", 1, "A right-to-left language needs dir=\"rtl\" on <html>")
    if not scan.title.strip():
        add("document-title", 1, "The page has no <title>")
    if not scan.viewport:
        add("viewport", 1, "No <meta name=\"viewport\">: the page may not reflow on small screens")
    for rule, line, message in scan.issues_raw:
        add(rule, line, message)
    for tag, a, line, wrapped in scan.controls:
        if not (wrapped or a.get("id") in scan.labels_for or a.get("aria-label") or a.get("aria-labelledby") or a.get("title")):
            add("label", line, f"<{tag} name=\"{a.get('name', '')}\"> has no label")
    for tag, a, line, text in scan.named:
        if not (text.strip() or a.get("aria-label") or a.get("aria-labelledby") or a.get("title")):
            add("button-name" if tag == "button" else "link-name", line, f"<{tag}> has no accessible name")
    levels = [level for level, _ in scan.headings]
    if 1 not in levels:
        add("page-has-h1", 1, "The page has no <h1>")
    for (previous, _), (level, line) in zip(scan.headings, scan.headings[1:]):
        if level > previous + 1:
            add("heading-order", line, f"Heading jumps from h{previous} to h{level}")
    for ident, lines in scan.ids.items():
        if len(lines) > 1:
            add("duplicate-id", lines[1], f"id \"{ident}\" is used {len(lines)} times")
    states = {s.get("state") for s in (spec or {}).get("states", [])}
    if states & {"error", "success", "loading", "offline"} and not scan.live:
        add("status-messages", 1, "The UX spec defines status states but nothing announces them (role=status/alert or aria-live)")
    text = " ".join(" ".join(scan.text).split()).lower()
    for item in (spec or {}).get("microcopy", []):
        wanted = " ".join(item.get("text", "").split()).lower()
        if wanted and wanted not in text:
            add("ux-microcopy", 1, f"Microcopy for \"{item.get('element')}\" is missing: \"{item.get('text')}\"")
    return found


def check_files(files: dict[str, str], spec: dict | None, language: str = "en") -> dict:
    """files: path -> content of the changed UI files. Returns the report the UX Reviewer receives."""
    violations, checked, skipped = [], [], []
    for path, content in files.items():
        if path.lower().endswith(UI_SUFFIXES):
            checked.append(path)
            violations += check_html(content, path, spec, language)
        else:
            skipped.append(path)
    counts = {}
    for v in violations:
        counts[v["severity"]] = counts.get(v["severity"], 0) + 1
    return {"checked": checked, "not_checked": skipped, "violations": violations, "counts": counts,
            "blocking": sum(1 for v in violations if v["severity"] in ("critical", "high"))}
