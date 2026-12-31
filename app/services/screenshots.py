"""Screenshots of UI mockups: the UI Designer's HTML page rendered by headless Chromium as PNG images, at a desktop
and a mobile width, so the owner sees the screens as pictures (and can enlarge them, download them, or give them to
other tasks).

The page is rendered with JavaScript off and every request outside the page itself blocked (agents' HTML is not
trusted). Screenshots are made when a UI variant is saved; for older variants they are made the first time they are
asked for. Without Chromium (Playwright not installed) nothing is made and the UI shows the live, sandboxed page.
"""
import threading
from pathlib import Path

VIEWS = {"desktop.png": {"width": 1280, "height": 800, "scale": 1},
         "mobile.png": {"width": 390, "height": 844, "scale": 2}}
MAX_HEIGHT = 5000  # px of page height kept in a screenshot (long pages are cut)
_lock = threading.Lock()  # one Chromium at a time


def available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


def render(html_path: Path) -> dict[str, bytes]:
    """{"desktop.png": bytes, "mobile.png": bytes} of the page; raises when Chromium is unavailable or fails."""
    from playwright.sync_api import sync_playwright
    html = html_path.read_text(encoding="utf-8")
    shots: dict[str, bytes] = {}
    with _lock, sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox", "--disable-gpu"])  # the container user has no sandbox rights
        try:
            for name, view in VIEWS.items():
                context = browser.new_context(viewport={"width": view["width"], "height": view["height"]},
                                              device_scale_factor=view["scale"], java_script_enabled=False,
                                              is_mobile=name == "mobile.png", offline=True)
                page = context.new_page()
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(("data:", "about:"))
                           else route.abort())
                page.set_content(html, wait_until="load", timeout=15000)
                box = page.locator("html").bounding_box() or {}
                height = min(MAX_HEIGHT, int(box.get("height") or view["height"]))
                shots[name] = page.screenshot(clip={"x": 0, "y": 0, "width": view["width"],
                                                    "height": max(view["height"], height)}, timeout=15000)
                context.close()
        finally:
            browser.close()
    return shots


def make_for(asset, root: Path) -> list[str]:
    """Render the asset's HTML and record the PNGs in asset.files (next to the HTML). Returns the formats made."""
    from app.services.graphics import asset_path
    if not available():
        return []
    html = asset_path(asset, "html")
    shots = render(html)
    files = dict(asset.files or {})
    for name, data in shots.items():
        target = html.with_suffix("." + name)  # ui-1-clean.desktop.png
        target.write_bytes(data)
        files[name] = str(target.relative_to(root))
    asset.files = files
    return list(shots)
