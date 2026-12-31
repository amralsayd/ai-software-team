"""What an agent may run and where. Standard library only: the executor service imports it too."""
import os
import re
from pathlib import PurePosixPath

# Programs an agent may start (first element of argv). No shells: arguments are never interpreted.
ALLOWED_PROGRAMS = {
    "python", "python3", "pytest", "node", "npm", "npx", "pnpm", "yarn", "go", "cargo", "mvn", "gradle",
    "java", "php", "composer", "phpunit", "ruby", "bundle", "rake", "dotnet", "make", "flutter", "dart",
}
MAX_ARGS = 40
MAX_ARG_CHARS = 500
# Worktrees live at <workspace root>/.dev/<project uuid>/tasks/<T-n> and .../sprints/<SP-n> (release checks)
# (and builds/V-n: a version being built into an app; setup/app: the app started from its technology's template)
TASK_SUBPATH = re.compile(r"^\.dev/[0-9a-f-]{36}/(parts/[a-z0-9][a-z0-9_-]{0,39}/)?"
                          r"(tasks/T-\d{1,6}|sprints/SP-\d{1,6}|builds/V-\d{1,6}|setup/app)$")
# a task worktree in a project folder (the direct work mode): <project files>/<project>/.worktrees/<part>/tasks/T-n
HOST_WORKTREE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}/\.worktrees/[a-z0-9][a-z0-9_-]{0,39}/"
                           r"(tasks/T-\d{1,6}|sprints/SP-\d{1,6}|builds/V-\d{1,6}|setup/app)$")
OUTPUT_LIMIT = 60_000


class PolicyError(ValueError):
    pass


def check_command(argv: list[str]) -> list[str]:
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise PolicyError("The command must be a non-empty list of strings")
    if len(argv) > MAX_ARGS or any(len(a) > MAX_ARG_CHARS or "\x00" in a for a in argv):
        raise PolicyError("The command is too long")
    program = argv[0]
    if "/" in program or program not in ALLOWED_PROGRAMS:
        raise PolicyError(f"{program!r} is not an allowed program. Allowed: {', '.join(sorted(ALLOWED_PROGRAMS))}")
    return argv


NODE_PROGRAMS = {"node", "npm", "npx", "pnpm", "yarn"}
FLUTTER_PROGRAMS = {"flutter", "dart"}


def sandbox_image(argv: list[str], default: str, node_image: str, flutter_image: str = "") -> str:
    """The image a command runs in: JavaScript tools in the Node.js image, Flutter and Dart in the Flutter image,
    everything else in the default one."""
    if argv and argv[0] in FLUTTER_PROGRAMS and flutter_image:
        return flutter_image
    return node_image if argv and argv[0] in NODE_PROGRAMS and node_image else default


# Commands that install a project's dependencies from a package registry: the only ones that may run with network
# (a stack profile's install step, or creating an app from a registry template)
INSTALL_COMMANDS = {
    ("composer", "install"), ("composer", "update"), ("composer", "create-project"), ("composer", "require"),
    ("npm", "ci"), ("npm", "install"), ("npm", "create"), ("npx", "create-*"), ("pnpm", "install"), ("yarn", "install"),
    ("pip", "install"), ("pip", "download"), ("python", "-m"), ("python3", "-m"),
    ("flutter", "pub"), ("flutter", "create"), ("dart", "pub"),
    ("bundle", "install"), ("gem", "install"), ("go", "mod"), ("cargo", "fetch"), ("dotnet", "restore"),
    ("mvn", "dependency:go-offline"), ("gradle", "dependencies"),
}
PYTHON_INSTALL = ("pip", "venv")


def is_install_command(argv: list[str]) -> bool:
    """True for a command that installs dependencies from a package registry (network allowed for it only)."""
    if len(argv) < 2:
        return False
    program, first = argv[0], argv[1]
    if program in ("python", "python3"):
        return first == "-m" and len(argv) > 2 and argv[2] in PYTHON_INSTALL
    if program == "npx":
        return first.startswith("create-")
    if program == "flutter":
        return first == "pub" and len(argv) > 2 and argv[2] == "get" or first == "create"
    if program == "dart":
        return first == "pub" and len(argv) > 2 and argv[2] == "get"
    if program == "go":
        return first == "mod" and len(argv) > 2 and argv[2] == "download"
    return (program, first) in INSTALL_COMMANDS


def with_offline_packages(argv: list[str]) -> tuple[list[list[str]], list[str]]:
    """Flutter and Dart fetch the project's packages before testing or building, from the network; the sandbox has
    none. So the packages are resolved first from the image's offline cache (`pub get --offline`), then the command
    runs without fetching again. Returns (commands to run first, the command)."""
    if len(argv) >= 2 and argv[0] == "flutter" and argv[1] in ("test", "build"):
        return [["flutter", "pub", "get", "--offline"]], (argv if "--no-pub" in argv else [*argv, "--no-pub"])
    if len(argv) >= 2 and argv[0] == "dart" and argv[1] == "test":
        return [["dart", "pub", "get", "--offline"]], argv
    return [], argv


def fit_test_command(argv: list[str], root) -> list[str]:
    """Smooth over a test command that cannot even start for a reason that is not the code's:
    `python -m unittest discover -s tests -t .` needs tests/__init__.py (else "Start directory is not importable");
    without the -t option the same tests run."""
    if len(argv) < 4 or argv[0] not in ("python", "python3") or argv[1:4] != ["-m", "unittest", "discover"]:
        return argv
    args = list(argv)
    start = None
    for flag in ("-s", "--start-directory"):
        if flag in args and args.index(flag) + 1 < len(args):
            start = args[args.index(flag) + 1]
    if start in (None, ".", "./"):
        return argv
    if os.path.isfile(os.path.join(str(root), start, "__init__.py")):
        return argv
    for flag in ("-t", "--top-level-directory"):
        while flag in args and args.index(flag) + 1 < len(args):
            i = args.index(flag)
            del args[i:i + 2]
    return args


def with_test_timeout(argv: list[str], seconds: int) -> list[str]:
    """Give each test its own time limit, so a test that hangs fails within `seconds` and is named in the output
    (instead of holding the whole run until the sandbox stops it): flutter test / dart test --timeout, node --test
    --test-timeout. A command that sets its own limit is kept as it is; 0 turns it off."""
    if not seconds or len(argv) < 2:
        return argv
    if argv[0] in ("flutter", "dart") and argv[1] == "test":
        if any(a == "--timeout" or a.startswith("--timeout=") for a in argv):
            return argv
        return [*argv[:2], f"--timeout={int(seconds)}s", *argv[2:]]
    if argv[0] == "node" and "--test" in argv:
        if any(a.startswith("--test-timeout") for a in argv):
            return argv
        i = argv.index("--test")
        return [*argv[:i + 1], f"--test-timeout={int(seconds) * 1000}", *argv[i + 1:]]
    return argv


def check_task_subpath(subpath: str) -> str:
    if not TASK_SUBPATH.match(subpath or ""):
        raise PolicyError("Not a task workspace")
    return subpath


def check_host_worktree(path: str, base: str) -> str:
    """A worktree in the project files folder on the host, for the direct work mode: nothing else can be mounted."""
    base = (base or "").rstrip("/")
    if not base.startswith("/") or not isinstance(path, str) or not path.startswith(base + "/") or ".." in path:
        raise PolicyError("Not a task worktree in the project files folder")
    if not HOST_WORKTREE.match(path[len(base) + 1:]):
        raise PolicyError("Not a task worktree in the project files folder")
    return path


def check_relative_path(path: str) -> str:
    """A path an agent writes or reads: relative, inside the workspace, never into .git."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path or "\\" in path:
        raise PolicyError(f"Invalid path {path!r}")
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts:
        raise PolicyError(f"{path} is outside the task workspace")
    if pure.parts and pure.parts[0] == ".git" or ".git" in pure.parts:
        raise PolicyError(f"{path}: the .git directory is managed by the platform")
    return os.path.normpath(path)


def tail(text: str, limit: int = OUTPUT_LIMIT) -> str:
    """Within `limit` characters: a failing test's error block is kept even when it is far from the end."""
    from app.execution.test_results import truncate
    return truncate(text, limit)
