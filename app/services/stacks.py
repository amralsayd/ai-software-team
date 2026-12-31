"""The technology a project (each of its parts) is built with, fixed by the owner: what the product is (an app, a
website, a service, a script...), the language and libraries, how it is tested and built into something to ship.

Kept in Project.code_settings["stack"][<part>] = {"preset": <a stack profile's key>, "notes": "..."}. The profiles
are the platform's catalog (app/services/stack_profiles.py): any technology, described and built on demand; the
BUILTINS below are only its first entries (the environments this machine already had). Every agent that writes,
reviews, tests or plans code gets the technology (context()), the analysis too (project_context()), and so does
CLAUDE.md; tests run in its sandbox image and each version is built into its deliverable (app/services/builds.py).

No technology chosen: the agents pick one themselves (projects made before this existed).
"""

# Packages that the Flutter sandbox image has in its offline cache (docker/flutter-sandbox/Dockerfile): tests and
# builds run without network, so a package outside this list cannot be fetched.
FLUTTER_PACKAGES = ["flutter_localizations", "intl", "sqflite", "sqflite_common_ffi", "path", "path_provider",
                    "shared_preferences", "provider", "uuid", "collection", "flutter_lints",
                    # phone features
                    "mobile_scanner", "camera", "google_mlkit_text_recognition", "flutter_tesseract_ocr", "geolocator",
                    "permission_handler", "file_picker", "share_plus", "csv", "image"]

BUILTINS = {
    "flutter": {
        "label": "Mobile app · Flutter (Android)", "product": "mobile app",
        "summary": "A Flutter app written in Dart 3, built for Android (an APK to install on phones).",
        "rules": [
            "Write Dart only: the app in lib/, tests in test/ with flutter_test. No Python, JavaScript, Kotlin or Java "
            "files (Flutter's own generated files under android/ excepted).",
            "Keep the standard Flutter project layout (pubspec.yaml, lib/main.dart, android/, test/); add dependencies "
            "to pubspec.yaml.",
            "Local data: SQLite through sqflite; settings through shared_preferences. Test database code against a real "
            "SQLite, never a fake: sqflite_common_ffi (dev dependency) with sqfliteFfiInit() and "
            "databaseFactoryFfi.openDatabase(inMemoryDatabasePath). The sandbox has no network, so pubspec.yaml must "
            "keep this block, which makes the sqlite3 package use the system SQLite instead of downloading one: "
            "hooks: user_defines: sqlite3: source: system.",
            "Arabic and right-to-left: flutter_localizations and intl; never hard-code left/right, use "
            "start/end (EdgeInsetsDirectional, AlignmentDirectional).",
            "Tests and builds run without network: use only the Flutter SDK and these packages: "
            + ", ".join(FLUTTER_PACKAGES) + ".",
            "Where the analysis names another platform's library (Room, Kotlin, Jetpack, SwiftUI, React Native), "
            "build the same thing with the Flutter equivalent above.",
            "There is no server unless the project has a backend part: where the analysis describes API endpoints "
            "(GET /..., POST /...), write them as Dart services and repositories in lib/ that the screens call "
            "directly; where it names native screens (Activity, Fragment, RecyclerView, OnClickListener, Intent), use "
            "Flutter widgets (a screen widget, ListView.builder, onTap, Navigator).",
            "Phone features: mobile_scanner for barcodes, camera, google_mlkit_text_recognition for text (Latin "
            "script) or flutter_tesseract_ocr for other scripts, geolocator, permission_handler, file_picker, "
            "share_plus and csv for files, image to resize and compress pictures (permission_handler: ^11.4.0, as "
            "version 12 needs Android 37). Declare the Android permissions they need in "
            "android/app/src/main/AndroidManifest.xml; with google_mlkit_text_recognition keep "
            "android/app/proguard-rules.pro with -dontwarn for com.google.mlkit.vision.text.chinese/devanagari/"
            "japanese/korean.** (the release build fails without it).",
        ],
        "test_command": ["flutter", "test"],
        "build": {"label": "Android app (APK)", "command": ["flutter", "build", "apk", "--release"],
                  "artifacts": ["build/app/outputs/flutter-apk/app-release.apk"], "extension": "apk"},
        "template": True,
    },
    "web": {
        "label": "Website · HTML, CSS and JavaScript", "product": "website",
        "summary": "A website of static HTML, CSS and JavaScript (ES modules), tested with Node's built-in test runner.",
        "rules": [
            "Pages in web/ (index.html first), styles and scripts beside them; plain ES modules, no build step and no "
            "framework that needs installing.",
            "Tests in tests/ with node:test and node:assert (no network, nothing to install): test the JavaScript "
            "logic as modules.",
            "Accessible, responsive pages; right-to-left when the project's language is Arabic.",
            "node --test ends only when nothing is left running: close every server, interval and timer a test "
            "starts (after() or t.after()), and never wait for a network call.",
        ],
        "test_command": ["node", "--test", "tests/"],
        "build": None, "template": True,
    },
    "python": {
        "label": "Service or tool · Python", "product": "service",
        "summary": "A Python 3.12 application (an API, a service or a command-line tool) using the standard library.",
        "rules": [
            "Code in a package under app/ (or src/), tests in tests/ with unittest (tests/__init__.py present).",
            "Standard library only unless the repository already has a dependency: nothing can be installed.",
            "Tests must end on their own: stop every server or thread a test starts (tearDown or addCleanup), give "
            "every wait a timeout, and never call the network.",
        ],
        "test_command": ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
        "build": None, "template": True,
    },
}


# what the first entries add to their description: the environment this machine already had, and their deliverable
BUILTINS["flutter"].update(image="ai-team-flutter-sandbox:2", deliverable="app", writable=True, memory_mb=3072,
                           started_marker="pubspec.yaml",
                           run={"setup": "flutter pub get", "run": "flutter run", "test": "flutter test",
                                "build": "flutter build apk --release"},
                           limits="Android only: an iOS app needs macOS with Xcode to be built.")
BUILTINS["web"].update(image="node:26-slim", deliverable="website", writable=False, memory_mb=1024,
                       started_marker="web/index.html", run={"run": "open web/index.html", "test": "node --test tests/"})
BUILTINS["python"].update(image="python:3.12-slim", deliverable="service", writable=False, memory_mb=1024,
                          started_marker="app/main.py",
                          run={"run": "python -m app.main", "test": "python -m unittest discover -s tests"})


def catalog() -> dict[str, dict]:
    """Every technology the platform knows (the catalog of stack profiles)."""
    from app.services import stack_profiles
    try:
        return stack_profiles.catalog()
    except Exception:  # noqa: BLE001  (no database yet, e.g. a migration in progress: the first entries)
        return {k: {"key": k, **v, "status": "ready", "source": "builtin", "install_command": [], "create_commands": [],
                    "hello_files": {}} for k, v in BUILTINS.items()}


def stack_of(project, part: str | None = None) -> dict | None:
    """The technology of a part (with the owner's notes), or None when none is chosen."""
    from app.services import code_parts
    name = code_parts.part_named(project, part)["name"]
    chosen = ((project.code_settings or {}).get("stack") or {}).get(name) or {}
    profile = catalog().get(chosen.get("preset") or "")
    if profile is None:
        return None
    return {**profile, "key": chosen["preset"], "notes": (chosen.get("notes") or "").strip()}


def image_for(project, part: str | None = None) -> dict:
    """How to run commands for this part, when its technology has its own environment: {image, writable, memory_mb,
    install}. {} for none chosen and for the first entries (the sandbox picks their image from the program, as before)."""
    stack = stack_of(project, part)
    if stack is None or not stack.get("image") or stack.get("source") == "builtin":
        return {}
    return {"image": stack["image"], "writable": stack.get("writable", True), "memory_mb": stack.get("memory_mb"),
            "install": stack.get("install_command") or []}


def run(runner, ws, argv: list[str], project, part: str | None = None, timeout: int | None = None,
        build: bool = False):
    """Run a project command in its technology's environment: the dependencies installed first (the only step with
    network), then the command offline. Returns the command's result (an install failure is returned instead)."""
    env = image_for(project, part)
    if not env:
        return runner.run(ws, argv, timeout=timeout, build=build) if build else runner.run(ws, argv, timeout=timeout)
    options = {"image": env["image"], "writable": env["writable"], "memory_mb": env["memory_mb"]}
    if env["install"]:
        installed = runner.run(ws, env["install"], timeout=timeout or 1800, network=True, **options)
        if installed.exit_code != 0:
            return installed
    return runner.run(ws, argv, timeout=timeout, build=build, **options)


def settings(project) -> dict:
    """{part: {"preset", "notes"}} as stored."""
    from app.services import code_parts
    raw = (project.code_settings or {}).get("stack") or {}
    return {p["name"]: {"preset": (raw.get(p["name"]) or {}).get("preset") or "",
                        "notes": (raw.get(p["name"]) or {}).get("notes") or ""} for p in code_parts.parts(project)}


def clean(given: dict, part_names: list[str]) -> dict:
    out = {}
    for name in part_names:
        item = (given or {}).get(name) or {}
        preset = item.get("preset") or ""
        known = catalog()
        if preset and preset not in known:
            raise ValueError(f"{preset}: not a known technology ({', '.join(known)})")
        if preset and known[preset]["status"] != "ready":
            raise ValueError(f"{known[preset]['label']}: its environment is not built yet (approve and build it first)")
        out[name] = {"preset": preset, "notes": str(item.get("notes") or "")[:4000]}
    return out


def _lines(stack: dict) -> list[str]:
    lines = [f"Product: {stack['product']}. {stack['summary']}", *[f"- {r}" for r in stack["rules"]],
             f"- Test command: {' '.join(stack['test_command'])}"]
    if stack.get("install_command"):
        lines.append(f"- Dependencies are installed with: {' '.join(stack['install_command'])} (before tests and "
                     "builds; the tests themselves run without network)")
    if stack.get("limits"):
        lines.append(f"- Limits of this environment: {stack['limits']}")
    if stack.get("build"):
        lines.append(f"- Each version is built into: {stack['build']['label']} ({' '.join(stack['build']['command'])})")
    if stack["notes"]:
        lines.append(f"- The owner's notes: {stack['notes']}")
    return lines


def context(project, part: str | None = None) -> str:
    """For the agents that write, review and test a task's code."""
    stack = stack_of(project, part)
    if stack is None:
        return ""
    return ("\n# Technology (fixed by the project owner: follow it; code in another language is rejected)\n"
            + "\n".join(_lines(stack)) + "\n")


def project_context(project) -> str:
    """For the analysis and planning agents: the technology of each part."""
    from app.services import code_parts
    sections = []
    for p in code_parts.parts(project):
        stack = stack_of(project, p["name"])
        if stack is not None:
            title = f"{p['name']} ({p['folder']}/)" if p["folder"] else "the project"
            sections.append(f"## {stack['label']} for {title}\n" + "\n".join(_lines(stack)))
    if not sections:
        return ""
    return ("# Technology (fixed by the project owner: plan, design and write tasks for it; where an earlier "
            "analysis names another technology, use this one)\n" + "\n\n".join(sections))


def presets_view() -> list[dict]:
    return [{"key": k, "label": v["label"], "product": v["product"], "summary": v["summary"], "rules": v["rules"],
             "test_command": " ".join(v["test_command"]), "build": v["build"] and v["build"].get("label"),
             "template": v.get("template", True), "status": v["status"], "deliverable": v.get("deliverable", "other"),
             "source": v.get("source"), "limits": v.get("limits", "")}
            for k, v in catalog().items()]


# --- suggesting one ----------------------------------------------------------------------------------------------

_KEYWORDS = {
    "flutter": ("android", "ios", "iphone", "mobile", "phone app", "smartphone", "play store", "app store",
                "تطبيق", "جوال", "هاتف", "موبايل", "أندرويد", "اندرويد", "آيفون"),
    "web": ("website", "web site", "web app", "webapp", "web page", "landing page", "portal", "dashboard", "browser",
            "موقع", "صفحة ويب", "منصة ويب", "لوحة تحكم", "متصفح"),
    "python": ("api", "backend", "service", "bot", "script", "command line", "cli", "data pipeline", "scraper",
               "خدمة", "واجهة برمجية", "بوت", "سكربت"),
}


def suggest(project) -> dict:
    """The idea analysis's suggestion (Product Strategist), else one from the words of the idea and brief."""
    known = catalog()
    stored = (project.code_settings or {}).get("suggested_stack") or {}
    if stored.get("preset") in known:
        return {**stored, "label": known[stored["preset"]]["label"]}
    if stored.get("description"):  # a technology the platform does not have yet: drafted on demand
        return {**stored, "preset": "", "label": stored["description"]}
    brief = project.brief or {}
    text = " ".join([project.name or "", project.description or "",
                     *[str(v) for v in brief.values() if isinstance(v, str)],
                     *[i for v in brief.values() if isinstance(v, list) for i in v if isinstance(i, str)]]).lower()
    scores = {key: [w for w in words if w in text] for key, words in _KEYWORDS.items()}
    best = max(scores, key=lambda k: (len(scores[k]), k == "web"))
    if not scores[best]:
        return {"preset": "web", "label": known["web"]["label"], "by": "default",
                "reason": "The idea does not say what kind of product it is; a website is the simplest start."}
    return {"preset": best, "label": known[best]["label"], "by": "keywords",
            "reason": f"The idea mentions: {', '.join(scores[best][:5])}."}


def started_marker(key: str) -> str:
    """A file that the app started from this technology's template has."""
    profile = catalog().get(key) or {}
    return profile.get("started_marker") or {"flutter": "pubspec.yaml", "web": "web/index.html",
                                             "python": "app/main.py"}.get(key, "")
