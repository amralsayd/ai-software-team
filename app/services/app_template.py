"""Start the app from its technology's template, once, before the first code task: the project's first output, a
"hello world" showing its name and idea, made the right way for its technology:

    flutter   `flutter create` (Android) in the sandbox, a first page with the name and idea (right-to-left for an
              Arabic project), a widget test; `flutter test`
    web       web/index.html with web/app.js, a node:test test; `node --test tests/`
    python    an app/ package with app/main.py, a unittest test; `python -m unittest`

Optionally, files written earlier for another technology are removed in the same commit. The commit goes on develop
(and the project folder), where the next tasks start; the Technology step then makes it the first version
(app/services/first_version.py).
"""
import json
import re
import shutil

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.execution import repo as repos
from app.models.project import Project
from app.services.audit import record_audit

BRANCH = "setup/app"


def _package(project: Project) -> str:
    name = re.sub(r"[^a-z0-9_]+", "_", (project.machine_name or "app").lower()).strip("_")
    return name if name and name[0].isalpha() else f"app_{name or 'main'}"


def _texts(project: Project) -> dict:
    arabic = project.language == "ar"
    idea = " ".join((project.description or "").split())[:300]
    return {"name": project.name, "idea": idea, "arabic": arabic,
            "first": "النسخة الأولى: المشروع جاهز للبناء، ومن هنا تبدأ المهام." if arabic else
                     "First version: the project is set up and ready; the tasks start from here."}


def _dart(text: str) -> str:
    return json.dumps(text, ensure_ascii=False).replace("$", "\\$")


FLUTTER_MAIN = """import 'package:flutter/material.dart';

/// The first version of the app: its name and idea, built and tested the right way. The tasks start from here.
const appName = @NAME@;
const appIdea = @IDEA@;
const firstVersion = @FIRST@;

void main() => runApp(const App());

class App extends StatelessWidget {
  const App({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: appName,
      debugShowCheckedModeBanner: false,
      theme: ThemeData(colorSchemeSeed: Colors.teal, useMaterial3: true),
      builder: (context, child) => Directionality(textDirection: @DIRECTION@, child: child!),
      home: const HelloPage(),
    );
  }
}

class HelloPage extends StatelessWidget {
  const HelloPage({super.key});

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Scaffold(
      appBar: AppBar(title: const Text(appName)),
      body: Center(
        child: Padding(
          padding: const EdgeInsetsDirectional.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(Icons.check_circle_outline, size: 72, color: Colors.teal),
              const SizedBox(height: 16),
              Text(appName, style: text.headlineMedium, textAlign: TextAlign.center),
              const SizedBox(height: 8),
              Text(appIdea, style: text.bodyLarge, textAlign: TextAlign.center),
              const SizedBox(height: 24),
              Text(firstVersion, style: text.bodySmall, textAlign: TextAlign.center),
            ],
          ),
        ),
      ),
    );
  }
}
"""

FLUTTER_TEST = """import 'package:flutter_test/flutter_test.dart';

import 'package:@PACKAGE@/main.dart';

void main() {
  testWidgets('the first page shows the app name and idea', (tester) async {
    await tester.pumpWidget(const App());
    expect(find.text(appName), findsWidgets);
    expect(find.text(firstVersion), findsOneWidget);
  });
}
"""


def _flutter_files(project: Project) -> dict[str, str]:
    t = _texts(project)
    main = (FLUTTER_MAIN.replace("@NAME@", _dart(t["name"])).replace("@IDEA@", _dart(t["idea"]))
            .replace("@FIRST@", _dart(t["first"]))
            .replace("@DIRECTION@", "TextDirection.rtl" if t["arabic"] else "TextDirection.ltr"))
    return {"lib/main.dart": main, "test/widget_test.dart": FLUTTER_TEST.replace("@PACKAGE@", _package(project)),
            "android/app/proguard-rules.pro": PROGUARD}


# Release builds shrink the app; ML Kit text recognition refers to language models the app does not include.
PROGUARD = """-dontwarn com.google.mlkit.vision.text.chinese.**
-dontwarn com.google.mlkit.vision.text.devanagari.**
-dontwarn com.google.mlkit.vision.text.japanese.**
-dontwarn com.google.mlkit.vision.text.korean.**
"""


WEB_STYLE = """body { font-family: system-ui, sans-serif; margin: 0; min-height: 100vh; display: grid; place-items: center;
       background: #f6f7f9; color: #1f2937; }
main { max-width: 40rem; padding: 2rem; text-align: center; }
.first { color: #0f766e; }
"""

WEB_APP = """// The first version of the site: its name and idea. The tasks start from here.
export const appName = @NAME@;

export function greeting(name = appName) {
  return String(name);
}

if (typeof document !== "undefined") {
  document.getElementById("name").textContent = greeting();
}
"""

WEB_TEST = """import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { appName, greeting } from "../web/app.js";

test("the first page shows the project's name", () => {
  assert.equal(greeting(), appName);
  const page = readFileSync(new URL("../web/index.html", import.meta.url), "utf8");
  assert.ok(page.includes('id="name"') && page.includes('src="app.js"'));
});
"""


def _web_files(project: Project) -> dict[str, str]:
    import html
    t = _texts(project)
    lang, direction = ("ar", "rtl") if t["arabic"] else ("en", "ltr")
    page = "\n".join([
        "<!doctype html>", f'<html lang="{lang}" dir="{direction}">', "<head>", '  <meta charset="utf-8">',
        '  <meta name="viewport" content="width=device-width, initial-scale=1">',
        f"  <title>{html.escape(t['name'])}</title>", '  <link rel="stylesheet" href="style.css">', "</head>", "<body>",
        "  <main>", f'    <h1 id="name">{html.escape(t["name"])}</h1>', f'    <p id="idea">{html.escape(t["idea"])}</p>',
        f'    <p id="first" class="first">{html.escape(t["first"])}</p>', "  </main>",
        '  <script type="module" src="app.js"></script>', "</body>", "</html>", ""])
    package = {"name": _package(project).replace("_", "-"), "private": True, "type": "module",
               "scripts": {"test": "node --test tests/"}}
    return {"web/index.html": page, "web/style.css": WEB_STYLE,
            "web/app.js": WEB_APP.replace("@NAME@", json.dumps(t["name"], ensure_ascii=False)),
            "tests/hello.test.mjs": WEB_TEST, "package.json": json.dumps(package, indent=2) + "\n"}


PY_MAIN = '''"""The first version: the project's name and idea. The tasks start from here."""

APP_NAME = @NAME@
IDEA = @IDEA@


def hello() -> str:
    return f"{APP_NAME}: {IDEA}" if IDEA else APP_NAME


if __name__ == "__main__":
    print(hello())
'''

PY_TEST = '''import unittest

from app.main import APP_NAME, hello


class FirstVersion(unittest.TestCase):
    def test_hello_names_the_project(self):
        self.assertIn(APP_NAME, hello())
'''


def _python_files(project: Project) -> dict[str, str]:
    t = _texts(project)
    main = PY_MAIN.replace("@NAME@", repr(t["name"])).replace("@IDEA@", repr(t["idea"]))
    return {"app/__init__.py": "", "app/main.py": main, "tests/__init__.py": "", "tests/test_hello.py": PY_TEST}


IGNORED = {  # what each technology's tools generate (an existing .gitignore is not replaced by their templates)
    "flutter": ["# Flutter", ".dart_tool/", ".flutter-plugins", ".flutter-plugins-dependencies", ".pub-cache/", ".pub/",
                "/build/", "*.iml", ".idea/", "android/.gradle/", "android/local.properties", "android/app/.cxx/",
                "coverage/"],
    "web": ["# Web", "node_modules/", "dist/", "coverage/"],
    "python": ["# Python", "__pycache__/", "*.pyc", ".pytest_cache/", ".venv/"],
}


SQLITE_HOOK = """
# Tests use a real SQLite (sqflite_common_ffi) from the system library: nothing is downloaded while building
hooks:
  user_defines:
    sqlite3:
      source: system
"""


def _sqlite_from_system(work) -> None:
    pubspec = work / "pubspec.yaml"
    if pubspec.exists() and "user_defines" not in pubspec.read_text():
        pubspec.write_text(pubspec.read_text().rstrip("\n") + "\n" + SQLITE_HOOK)


def _ignore(work, key: str) -> None:
    """The technology's generated files in .gitignore, added to the lines already there."""
    path = work / ".gitignore"
    lines = path.read_text().splitlines() if path.exists() else []
    missing = [line for line in IGNORED.get(key, []) if line not in lines]
    if missing:
        path.write_text("\n".join([*lines, "", *missing]).strip("\n") + "\n")


def _plan(project: Project, stack: dict) -> tuple[list[list[str]], dict[str, str], list[str]]:
    """(commands that make the app, the hello-world files written over them, the test command)."""
    if stack["key"] == "flutter":
        return ([["flutter", "create", "--no-pub", "--project-name", _package(project), "--org", "dev.aiteam",
                  "--platforms", "android", "."]], _flutter_files(project), ["flutter", "test"])
    if stack["key"] == "web":
        return [], _web_files(project), ["node", "--test", "tests/"]
    if stack["key"] == "python":
        return [], _python_files(project), ["python", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"]
    if stack.get("create_commands") or stack.get("hello_files"):  # any other technology: from its stack profile
        t = _texts(project)
        values = {"name": t["name"], "idea": t["idea"], "package": _package(project)}
        files = {path: _render(content, values) for path, content in (stack.get("hello_files") or {}).items()}
        return list(stack.get("create_commands") or []), files, list(stack.get("test_command") or [])
    raise HTTPException(status_code=409, detail=f"{stack['label']} has no template to start from")


def _render(text: str, values: dict) -> str:
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def started(project: Project, part: str | None = None) -> bool:
    """develop already has the app of the part's technology."""
    from app.services import code_parts, stacks
    stack = stacks.stack_of(project, part)
    if stack is None or not stack.get("template"):
        return False
    code = code_parts.code(project, part)
    if not repos.has_commits(code.target):
        return False
    return bool(repos.git(["ls-tree", "--name-only", repos.DEVELOP, stacks.started_marker(stack["key"])],
                          code.target, check=False))


def start(db: Session, project: Project, part: str | None, remove: list[str], actor: str) -> dict:
    from app.execution import sandbox
    from app.services import code_parts, project_repo, stacks
    stack = stacks.stack_of(project, part)
    if stack is None or not stack.get("template"):
        raise HTTPException(status_code=409, detail="Choose the project's technology and save it first")
    name = code_parts.part_named(project, part)["name"]
    if code_parts._busy(db, project):
        raise HTTPException(status_code=409, detail="Agents are working on tasks: start the app when none is in "
                                                    "progress, review or testing")
    code = repos.ensure_code(project, name)
    problem = project_repo.pull(code)  # your latest commits on develop first
    if problem:
        raise HTTPException(status_code=409, detail=problem)
    marker = stacks.started_marker(stack["key"])
    if repos.git(["ls-tree", "--name-only", repos.DEVELOP, marker], code.repo, check=False):
        raise HTTPException(status_code=409, detail=f"The app is already started: develop has {marker}")
    top = set(repos.git(["ls-tree", "--name-only", repos.DEVELOP], code.repo).split("\n"))
    unknown = [p for p in remove if p not in top or p in (".git", "")]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Not in the code: {', '.join(unknown)}")
    work = code.root / "setup" / "app"
    with repos.lock_for(project.id):
        if work.exists():
            repos.git(["worktree", "remove", "--force", str(work)], code.repo, check=False)
            shutil.rmtree(work, ignore_errors=True)
        repos.git(["worktree", "prune"], code.repo, check=False)
        repos.git(["branch", "-D", BRANCH], code.repo, check=False)
        work.parent.mkdir(parents=True, exist_ok=True)
        repos.git(["worktree", "add", "--quiet", "-b", BRANCH, str(work), repos.DEVELOP], code.repo)
    try:
        if remove:
            repos.git(["rm", "-r", "--quiet", "--", *remove], work)
        ws = repos.TaskWorkspace(work, "setup", BRANCH, code)
        outputs = []
        make, files, test = _plan(project, stack)
        from app.services import stack_profiles
        env = stacks.image_for(project, name)  # (a technology with its own environment: its image, install first)
        for argv in [*make, None, test]:
            if argv is None:  # the hello world, over the template
                for path, content in files.items():
                    ws.write_file(path, content)
                _ignore(work, stack["key"])
                if stack["key"] == "flutter":
                    _sqlite_from_system(work)
                continue
            if not env:
                result = sandbox.current().run(ws, argv, timeout=1500)
            elif argv is test:
                result = stacks.run(sandbox.current(), ws, argv, project, name, timeout=1800)
            else:  # creating the app may fetch a registry template: network only for commands that install
                result = sandbox.current().run(ws, argv, timeout=1800, image=env["image"], writable=env["writable"],
                                               memory_mb=env["memory_mb"],
                                               network=stack_profiles._creates_from_registry(argv))
            outputs.append(f"$ {' '.join(argv)}\n{result.output[-3000:]}")
            if result.exit_code != 0:
                raise HTTPException(status_code=502, detail=f"{' '.join(argv)} failed (exit code {result.exit_code}): "
                                                            f"{result.output[-1500:]}")
        for junk in (".dart_tool", "build"):  # (ignored by the template's .gitignore; never committed)
            shutil.rmtree(work / junk, ignore_errors=True)
        repos.git(["add", "-A"], work)
        added = len([line for line in repos.git(["diff", "--cached", "--name-status"], work).splitlines()
                     if line.startswith("A")])
        message = f"Start the app: {stack['label']} (the first output: a hello world with the project's name and idea)"
        if remove:
            message += f"\n\nRemoved code written earlier for another technology: {', '.join(remove)}"
        repos.git(["commit", "--quiet", "-m", message], work)
        sha = repos.git(["rev-parse", "HEAD"], work)
        with repos.lock_for(project.id):
            repos.merge_into(code.repo, repos.DEVELOP, BRANCH, f"Merge {BRANCH} into {repos.DEVELOP}")
    finally:
        with repos.lock_for(project.id):
            repos.git(["worktree", "remove", "--force", str(work)], code.repo, check=False)
            shutil.rmtree(work, ignore_errors=True)
            repos.git(["branch", "-D", BRANCH], code.repo, check=False)
    repos.publish(code)
    record_audit(db, actor=actor, action="project.app_started", entity_type="project", entity_id=project.id,
                 project_id=project.id, after={"part": name, "technology": stack["key"], "commit": sha, "removed": remove})
    db.commit()
    from app.services import project_docs
    project_docs.touch(project.id)
    return {"commit": sha, "added": added, "removed": remove, "output": "\n".join(outputs)[-6000:]}
