"""End-to-end browser tests of the web UI (phase 8).

Runs from the host, next to `docker compose up`:

    python3 tests/e2e/run_e2e.py

It never touches your data: it creates a separate database (<POSTGRES_DB>_e2e), starts a second API on port 8001
inside the api container (simulation mode, a generated admin password), and drives a headless Chromium in a
throwaway container on the compose network through the Chrome DevTools Protocol. Needs: Docker, Python 3 with
`websocket-client`, and a browser image (E2E_BROWSER_IMAGE, default a Playwright image; only its Chromium is used).

Flows: sign in, dashboard, create a project with a brief, idea analysis and approval, requirement analysis and
approval, sprint plan approved from the approvals inbox, sprint start, agents (develop, review, test), release with
both approvals, ZIP import with progress, live activity, usage report, settings without secrets, Arabic layout.
"""
import io
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import websocket  # websocket-client

ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("E2E_BROWSER_IMAGE", "mcr.microsoft.com/playwright/python:v1.65.3-noble")
NETWORK = os.environ.get("E2E_NETWORK", "ai-software-team_default")
CDP_PORT = int(os.environ.get("E2E_CDP_PORT", "9223"))
BROWSER = "ai-team-e2e-browser"
ARTIFACTS = Path(__file__).resolve().parent / "artifacts"  # screenshots and page text of failed flows
BASE = "http://api:8001/ui/"
FORWARDER = """
import os, socket, threading
def pipe(a, b):
    try:
        while (data := a.recv(65536)):
            b.sendall(data)
    except OSError:
        pass
    finally:
        a.close(); b.close()
server = socket.socket(); server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("0.0.0.0", int(os.environ["FORWARD_PORT"]))); server.listen(16)
while True:
    client, _ = server.accept()
    try:
        upstream = socket.create_connection(("127.0.0.1", 9222))
    except OSError:  # Chromium is not listening yet
        client.close()
        continue
    threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
    threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
"""
results: list[tuple[str, bool, str]] = []


def env_file() -> dict:
    values = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def sh(*args, check=True, input_=None) -> str:
    done = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, input=input_)
    if check and done.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:4])}…: {done.stderr.strip()[-400:]}")
    return done.stdout.strip()


# --- environment -------------------------------------------------------------------------------------------

def start_environment(password: str) -> None:
    cfg = env_file()
    user, db = cfg.get("POSTGRES_USER", "ai_team"), cfg.get("POSTGRES_DB", "ai_software_team")
    e2e_db = f"{db}_e2e"
    url = f"postgresql+psycopg://{user}:{cfg['POSTGRES_PASSWORD']}@db:5432/{e2e_db}"
    sh("docker", "compose", "exec", "-T", "db", "psql", "-U", user, "-d", "postgres", "-q", "-c",
       f'DROP DATABASE IF EXISTS "{e2e_db}" WITH (FORCE)')
    sh("docker", "compose", "exec", "-T", "db", "psql", "-U", user, "-d", "postgres", "-q", "-c", f'CREATE DATABASE "{e2e_db}"')
    sh("docker", "compose", "exec", "-T", "-e", f"DATABASE_URL={url}", "api", "alembic", "upgrade", "head")
    stop_api()
    env = {"DATABASE_URL": url, "ADMIN_USERNAME": "admin", "ADMIN_PASSWORD": password,
           "JWT_SECRET": secrets.token_urlsafe(48), "LLM_DEFAULT_MODE": "simulation", "SIMULATION_DELAY_SECONDS": "0.2",
           "WORKSPACE_ROOT": "/tmp/e2e-workspace", "EXECUTION_BACKEND": "process", "AUTO_QUALITY": "true",
           "INCEPTION_GATE": "true", "RELEASE_POLL_SECONDS": "0"}
    flags = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
    sh("docker", "compose", "exec", "-d", *flags, "api", "sh", "-c",
       "rm -rf /tmp/e2e-workspace; mkdir -p /tmp/e2e-workspace; echo $$ > /tmp/e2e-api.pid; "
       "exec uvicorn app.main:app --host 0.0.0.0 --port 8001 --log-level warning")
    for _ in range(60):
        if sh("docker", "compose", "exec", "-T", "api", "python", "-c",
              "import urllib.request;print(urllib.request.urlopen('http://localhost:8001/health').status)", check=False) == "200":
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("The e2e API did not start")
    sh("docker", "rm", "-f", BROWSER, check=False)
    # Chromium listens on 127.0.0.1:9222 inside its container only; a small forwarder exposes it to the host port.
    sh("docker", "run", "-d", "--rm", "--name", BROWSER, "--network", NETWORK, "-p", f"127.0.0.1:{CDP_PORT}:{CDP_PORT}",
       "--shm-size=512m", "-e", f"FORWARD_PORT={CDP_PORT}", "-e", f"FORWARDER={FORWARDER}", IMAGE, "sh", "-c",
       "$(ls /ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell | head -1) --no-sandbox --disable-gpu "
       "--remote-debugging-port=9222 --remote-allow-origins=* --window-size=1280,900 --lang=en-US about:blank & "
       'exec python3 -c "$FORWARDER"')
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=2)
            return
        except (OSError, ValueError):
            time.sleep(0.5)
    raise RuntimeError("The browser did not start")


def stop_api() -> None:
    sh("docker", "compose", "exec", "-T", "api", "sh", "-c",
       "test -f /tmp/e2e-api.pid && kill $(cat /tmp/e2e-api.pid) 2>/dev/null; rm -f /tmp/e2e-api.pid; true", check=False)


def stop_environment() -> None:
    sh("docker", "rm", "-f", BROWSER, check=False)
    stop_api()


# --- a small DevTools client ----------------------------------------------------------------------------------

class Page:
    def __init__(self):
        targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/list").read())
        page = next(t for t in targets if t["type"] == "page")
        path = page["webSocketDebuggerUrl"].split("/devtools/", 1)[1]
        ws_url = f"ws://127.0.0.1:{CDP_PORT}/devtools/{path}"  # through the forwarder
        self.ws = websocket.create_connection(ws_url, timeout=60, suppress_origin=True)
        self.next_id = 0
        self.send("Page.enable")
        self.send("Runtime.enable")
        self.send("DOM.enable")

    def send(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.ws.recv())
            if message.get("id") == self.next_id:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message.get("result", {})

    def js(self, expression: str):
        result = self.send("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True})
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"].get("exception", {}).get("description", "JS error"))
        return result["result"].get("value")

    def goto(self, url: str) -> None:
        self.send("Page.navigate", {"url": url})
        self.wait("document.readyState === 'complete'")

    def wait(self, condition: str, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.js(f"Promise.resolve({condition}).then(Boolean)"):  # conditions may be async
                    return
            except RuntimeError:
                pass
            time.sleep(0.2)
        raise AssertionError(f"Timed out waiting for: {condition}")

    def click(self, text: str, within: str = "document") -> None:
        """Click the visible button whose text is exactly `text`."""
        self.wait(f"[...{within}.querySelectorAll('button')].some(b => b.textContent.trim() === {json.dumps(text)} && b.offsetParent && !b.disabled)")
        self.js(f"[...{within}.querySelectorAll('button')].find(b => b.textContent.trim() === {json.dumps(text)} && b.offsetParent && !b.disabled).click()")

    def fill(self, selector: str, value: str) -> None:
        self.wait(f"document.querySelector({json.dumps(selector)})")
        self.js(f"(() => {{ const e = document.querySelector({json.dumps(selector)}); e.value = {json.dumps(value)};"
                " e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); })()")

    def text(self, selector: str = "#project-view") -> str:
        return self.js(f"document.querySelector({json.dumps(selector)})?.innerText || ''")

    def upload(self, selector: str, path_in_browser: str) -> None:
        root = self.send("DOM.getDocument")["root"]["nodeId"]
        node = self.send("DOM.querySelector", {"nodeId": root, "selector": selector})["nodeId"]
        self.send("DOM.setFileInputFiles", {"nodeId": node, "files": [path_in_browser]})
        self.js(f"document.querySelector({json.dumps(selector)}).dispatchEvent(new Event('change', {{bubbles: true}}))")


def step(name: str):
    def decorator(fn):
        def run(page: Page, ctx: dict):
            started = time.monotonic()
            try:
                fn(page, ctx)
                results.append((name, True, f"{time.monotonic() - started:.1f}s"))
                print(f"PASS  {name}")
            except Exception as exc:  # report, keep evidence, continue with the next flow
                results.append((name, False, str(exc)[:300]))
                print(f"FAIL  {name}: {str(exc)[:300]}")
                ARTIFACTS.mkdir(exist_ok=True)
                slug = "".join(c if c.isalnum() else "-" for c in name.lower())[:40]
                try:
                    import base64
                    shot = page.send("Page.captureScreenshot", {"format": "png"})["data"]
                    (ARTIFACTS / f"{slug}.png").write_bytes(base64.b64decode(shot))
                    (ARTIFACTS / f"{slug}.txt").write_text(page.text("body"))
                except Exception:
                    pass
        return run
    return decorator


def project_view_tab(page: Page, tab: str) -> None:
    page.js(f"[...document.querySelectorAll('[role=tab]')].find(b => b.dataset.tab === {json.dumps(tab)}).click()")


# --- flows ---------------------------------------------------------------------------------------------------

@step("Sign in and land on the dashboard")
def sign_in(page, ctx):
    page.goto(BASE)
    page.js("localStorage.setItem('lang', 'en'); sessionStorage.clear()")
    page.goto(BASE)
    page.fill("#login-form input[name=username]", "admin")
    page.fill("#login-form input[name=password]", ctx["password"])
    page.js("document.querySelector('#login-form button[type=submit]').click()")
    page.wait("document.querySelector('#project-view h1')?.textContent === 'Dashboard'")


@step("Create a project with a brief")
def create_project(page, ctx):
    page.js("document.getElementById('new-project').click()")
    page.fill("form.project-form input[name=name]", "E2E Library")
    page.fill("form.project-form textarea[name=description]", "Members borrow and return library books online")
    page.fill("form.project-form textarea[name=problem]", "Members queue at the desk to borrow books")
    page.click("Create project")
    page.wait("document.querySelector('.project-name')?.textContent.startsWith('E2E Library')")


@step("Idea analysis by three agents, approved")
def idea(page, ctx):
    page.click("Analyse the idea")
    page.wait("[...document.querySelectorAll('button')].some(b => b.textContent === 'Approve')", 60)
    page.click("Approve")
    page.wait("document.querySelector('#project-view').innerText.includes('The idea is approved')", 30)


@step("Requirement analysis by six agents, approved")
def requirement(page, ctx):
    project_view_tab(page, "requirements")
    page.wait("document.querySelectorAll('button.req').length > 0")
    page.js("document.querySelector('button.req').click()")
    page.click("Analyse")
    page.wait("[...document.querySelectorAll('button')].some(b => b.textContent === 'Approve')", 90)
    page.click("Approve")
    page.wait("fetch('/api/v1/projects/' + state.project.id + '/requirements', {headers: {Authorization: 'Bearer ' + state.token}})"
              ".then(r => r.json()).then(list => list.some(r => r.analysis_status === 'approved'))", 30)


@step("Sprint planned, approved from the approvals inbox, started")
def sprint(page, ctx):
    project_view_tab(page, "sprints")
    page.fill("input[aria-label='Capacity (points)']", "8")
    page.click("Ask the Scrum Master to plan")
    page.wait("document.querySelector('#project-view').innerText.includes('Why this selection')", 60)
    page.js("document.querySelector('[data-view=approvals]').click()")
    page.wait("document.querySelector('#project-view').innerText.includes('Sprint plan · SP-1')")
    assert page.js("document.getElementById('approval-count').textContent") == "1", "the badge counts one approval"
    page.click("Approve")
    page.wait("document.querySelector('#project-view').innerText.includes('Nothing here.')")
    page.js("[...document.querySelectorAll('#project-list button')].find(b => b.textContent === 'E2E Library').click()")
    page.wait("document.querySelector('.project-name')?.textContent.startsWith('E2E Library')")
    project_view_tab(page, "sprints")
    page.click("Start the sprint")
    page.wait("document.querySelector('#project-view').innerText.includes('Run agents on ready tasks')")


@step("Agents develop, review and test until tasks are done")
def agents(page, ctx):
    page.click("Run agents on ready tasks")
    page.wait("document.querySelector('.banner')?.innerText.includes('Agents started on')")
    page.wait("[...document.querySelectorAll('.column')].some(c => c.querySelector('h4')?.innerText.startsWith('done') && c.querySelectorAll('.task-card').length > 0)", 240)
    done = page.js("[...document.querySelectorAll('.column')].find(c => c.querySelector('h4').innerText.startsWith('done')).querySelector('.task-card').innerText")
    assert "Tests: passed" in done and "Code review: approved" in done, done


@step("Task details show history, agent work and quality")
def details(page, ctx):
    page.js("[...[...document.querySelectorAll('.column')].find(c => c.querySelector('h4').innerText.startsWith('done'))"
            ".querySelector('.task-card').querySelectorAll('button')].find(b => b.textContent === 'Details').click()")
    page.wait("document.getElementById('detail-panel')?.innerText.includes('Agent work')")
    text = page.text("#detail-panel")
    assert "History" in text and "Quality" in text and "Acceptance criteria" in text, text[:300]


@step("Release: approve the push and pull request, then the merge")
def release(page, ctx):
    page.js("document.getElementById('detail-panel')?.remove()")
    page.click("Prepare release")
    page.click("Approve release")  # waits until the release is prepared
    page.click("Approve merge")
    page.wait("[...document.querySelectorAll('.story')].some(s => s.innerText.includes('→ simulated remote') && s.querySelector('.status.merged'))", 60)


@step("Live activity shows agent runs")
def activity(page, ctx):
    page.js("document.querySelector('[data-view=activity]').click()")
    page.wait("document.querySelector('[role=status].chip')?.textContent === 'Live'")
    page.wait("[...document.querySelectorAll('.feed li')].some(li => li.innerText.includes('Scrum Master'))")


@step("Usage report counts simulated runs at no cost")
def usage(page, ctx):
    page.js("document.querySelector('[data-view=usage]').click()")
    page.wait("document.querySelector('#project-view').innerText.includes('simulated runs')")
    assert "By agent" in page.text(), page.text()[:300]


@step("Import a ZIP archive with progress")
def import_zip(page, ctx):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("app/main.py", "print('hello')\n")
        archive.writestr("README.md", "# Imported\n")
        archive.writestr(".env", "SECRET=1\n")
    local = ROOT / "tests" / "e2e" / ".e2e-import.zip"
    local.write_bytes(buffer.getvalue())
    try:
        sh("docker", "cp", str(local), f"{BROWSER}:/tmp/e2e-import.zip")
    finally:
        local.unlink(missing_ok=True)
    page.js("document.querySelector('[data-view=import]').click()")
    page.wait("document.querySelector('select[aria-label=Source]')")
    page.js("const s = document.querySelector('select[aria-label=Source]'); s.value = 'zip'; s.dispatchEvent(new Event('change'))")
    page.fill("input[aria-label='Project name']", "E2E Imported")
    page.upload("input[aria-label='ZIP archive']", "/tmp/e2e-import.zip")
    page.click("Import")
    page.wait("document.querySelector('.project-name')?.textContent.startsWith('E2E Imported')", 60)


@step("Settings show no secrets")
def settings_page(page, ctx):
    page.js("document.querySelector('[data-view=settings]').click()")
    page.wait("document.querySelector('#project-view').innerText.includes('Repository credentials')")
    assert ctx["password"] not in page.text(), "the admin password must never appear"


@step("Users and roles: a viewer sees only their project, without actions")
def users_and_roles(page, ctx):
    viewer_password = secrets.token_urlsafe(14)
    page.js("document.querySelector('[data-view=users]').click()")
    page.wait("document.querySelector('#project-view h1')?.textContent === 'Users'")
    page.fill("input[aria-label=Username]", "e2e.viewer")
    page.fill("input[aria-label='Display name']", "E2E Viewer")
    page.fill("input[aria-label='Initial password']", viewer_password)
    page.js("[...document.querySelectorAll('#project-view label')].find(l => l.textContent.includes('Can create projects'))"
            ".querySelector('input').checked = false")
    page.click("Create user")
    page.wait("document.querySelector('#project-view').innerText.includes('@e2e.viewer')")
    page.js("[...document.querySelectorAll('#project-list button')].find(b => b.textContent === 'E2E Library').click()")
    page.wait("document.querySelector('.project-name')?.textContent.startsWith('E2E Library')")
    project_view_tab(page, "members")
    page.fill("input[aria-label='Username to add']", "e2e.viewer")
    page.click("Add member")
    page.wait("document.querySelector('#project-view').innerText.includes('@e2e.viewer')")
    page.js("document.getElementById('logout').click()")
    page.fill("#login-form input[name=username]", "e2e.viewer")
    page.fill("#login-form input[name=password]", viewer_password)
    page.js("document.querySelector('#login-form button[type=submit]').click()")
    page.wait("document.querySelector('#project-view h1')?.textContent === 'Dashboard'")
    names = page.js("[...document.querySelectorAll('#project-list button')].map(b => b.textContent)")
    assert names == ["E2E Library"], names  # not the imported project
    assert page.js("document.querySelector('[data-view=users]').closest('li').hidden"), "the Users page is for admins"
    assert page.js("document.getElementById('new-project').hidden"), "a viewer cannot create projects"
    page.js("[...document.querySelectorAll('#project-list button')].find(b => b.textContent === 'E2E Library').click()")
    page.wait("document.querySelector('.role-chip')?.textContent === 'Viewer'")
    project_view_tab(page, "requirements")
    page.wait("document.querySelectorAll('button.req').length > 0")
    assert page.js("document.querySelector('form[data-perm=\"requirements.edit\"]').hidden"), "no new-requirement form"
    project_view_tab(page, "sprints")
    page.wait("document.querySelector('.board')")
    assert page.js("[...document.querySelectorAll('[data-perm=\"tasks.move\"]')].every(e => e.hidden)"), "no task moves"
    status = page.js("fetch('/api/v1/projects/' + state.project.id + '/requirements', {method: 'POST', headers: {"
                     "'Content-Type': 'application/json', Authorization: 'Bearer ' + state.token}, body: JSON.stringify("
                     "{title: 'Sneaky', description: 'Not allowed'})}).then(r => r.status)")
    assert status == 403, status  # the API refuses it too


@step("Arabic layout: right to left, translated navigation")
def arabic(page, ctx):
    page.js("document.getElementById('lang-toggle').click()")
    page.wait("document.documentElement.dir === 'rtl'")
    page.js("document.querySelector('[data-view=dashboard]').click()")
    page.wait("document.querySelector('#project-view h1')?.textContent === 'لوحة التحكم'")
    page.js("document.getElementById('lang-toggle').click()")


FLOWS = [sign_in, create_project, idea, requirement, sprint, agents, details, release, activity, usage, import_zip,
         settings_page, users_and_roles, arabic]


def main() -> int:
    password = secrets.token_urlsafe(18)  # a fresh test password for the throwaway e2e instance
    try:
        start_environment(password)
        page = Page()
        ctx = {"password": password}
        for flow in FLOWS:
            flow(page, ctx)
            if not results[-1][1] and flow in (sign_in, create_project):
                break  # nothing after it can work
    finally:
        stop_environment()
    passed = sum(ok for _, ok, _ in results)
    print(f"\n{passed}/{len(results)} end-to-end flows passed")
    return 0 if passed == len(results) == len(FLOWS) else 1


if __name__ == "__main__":
    sys.exit(main())
