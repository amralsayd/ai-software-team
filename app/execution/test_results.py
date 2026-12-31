"""Reading test output: which tests failed (Flutter and Dart, Python unittest and pytest, Node's test runner), and
which error blocks to keep when the output is too long to keep whole. Standard library only (the executor uses it).

A task is judged on the failures its own change brings: app/services/execution.py compares the failing tests with
those that already fail on the code the task started from (baseline).
"""
import re

_FLUTTER_E = re.compile(r"^\d+:\d\d \+\d+(?: ~\d+)?(?: -\d+)?: (?:/workspace/)?(\S+\.dart): (.+?) \[E\]\s*$", re.M)
_FLUTTER_LIST = re.compile(r"^Failing tests:\n((?:[ \t]+\S.*\n?)+)", re.M)
_FLUTTER_ITEM = re.compile(r"^\s+(?:/workspace/)?(\S+\.dart): (.+?)\s*$")
_UNITTEST = re.compile(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)", re.M)
_PYTEST = re.compile(r"^(?:FAILED|ERROR) (\S+::\S+)", re.M)
_NODE_TAP = re.compile(r"^\s*not ok \d+ - (.+?)\s*$", re.M)
_NODE_SPEC = re.compile(r"^\s*✖ (.+?)(?: \([\d.]+m?s\))?\s*$", re.M)

# where a failure's explanation starts, per runner (each block is kept up to the next block or BLOCK chars)
_BLOCK_START = re.compile(r"^(?:══╡ EXCEPTION CAUGHT.*|={10,}\n(?:FAIL|ERROR): .*|FAIL: .*|ERROR: .*|not ok \d+ - .*|"
                          r"_{5,} .+ _{5,}|Failing tests:)$", re.M)
BLOCK = 2500


def failing_tests(output: str) -> set[str] | None:
    """The names of the failing tests ("file: test"), or None when the output says nothing a runner would print."""
    found: set[str] = set()
    for path, name in _FLUTTER_E.findall(output):
        found.add(f"{path}: {name.strip()}")
    for block in _FLUTTER_LIST.findall(output):
        for line in block.splitlines():
            match = _FLUTTER_ITEM.match(line)
            if match:
                found.add(f"{match.group(1)}: {match.group(2).strip()}")
    found |= {where if where.endswith(f".{name}") else f"{where}.{name}"  # (Python 3.12 prints the full path)
              for name, where in _UNITTEST.findall(output)}
    found |= set(_PYTEST.findall(output))
    found |= {name for name in _NODE_TAP.findall(output) if not name.startswith("tests ")}
    found |= set(_NODE_SPEC.findall(output))
    if found:
        return found
    if re.search(r"All tests passed|^OK\b|\b0 failed\b|# fail 0", output, re.M):
        return set()
    return None


def truncate(text: str, limit: int) -> str:
    """Keep the output within `limit` characters: the error block of each failing test first (they are what the agent
    needs to fix), then the end of the output."""
    if len(text) <= limit:
        return text
    starts = [m.start() for m in _BLOCK_START.finditer(text)]
    error_lines = [m.group(0) for m in re.finditer(r"^.*\[E\]\s*$", text, re.M)]
    if not starts and not error_lines:
        return "[... output truncated ...]\n" + text[-limit:]
    kept, budget = [], int(limit * 0.55)
    for i, start in enumerate(starts):
        end = min(starts[i + 1] if i + 1 < len(starts) else len(text), start + BLOCK)
        block = text[start:end].rstrip()
        if len(block) > budget:
            break
        kept.append(block)
        budget -= len(block) + 1
    lines = "\n".join(dict.fromkeys(error_lines))[: max(budget, 0)]
    head = "\n\n".join(kept) + ("\n\n" + lines if lines else "")
    rest = max(limit - len(head) - 120, 1000)
    return (f"[... output shortened: the failing tests' errors first, then the end of the output ...]\n{head}\n\n"
            f"[... the end of the output ...]\n{text[-rest:]}")


_ERROR_LINE = re.compile(r"^\s*(Expected: .*|Actual: .*|.*Error: .*|.*Exception: .*|AssertionError.*|"
                         r"pumpAndSettle timed out|Test timed out after .*|.*failed: .*)$", re.M)


def summary(output: str, limit: int = 600) -> str:
    """One readable line for a person: which tests fail and the first error they show (instead of the output's end)."""
    failing = failing_tests(output)
    errors = list(dict.fromkeys(m.strip() for m in _ERROR_LINE.findall(output)))[:3]
    if not failing:
        return output[-limit:].strip()
    names = sorted(failing)
    text = f"{len(names)} failing test(s): " + "; ".join(names[:4]) + (f" (+{len(names) - 4} more)" if len(names) > 4 else "")
    if errors:
        text += " — " + " / ".join(errors)
    return text[:limit]


def test_file(name: str) -> str | None:
    """The file a failing test's name points to ("test/a_test.dart: x" -> test/a_test.dart, tests.test_a.A.t ->
    tests/test_a.py, tests/test_a.py::t -> tests/test_a.py)."""
    if ".dart: " in name:
        return name.split(": ", 1)[0]
    if "::" in name:
        return name.split("::", 1)[0]
    parts = name.split(".")
    classes = [i for i, p in enumerate(parts) if p[:1].isupper()]
    return "/".join(parts[:classes[0]]) + ".py" if classes and classes[0] > 0 else None  # (module.Class.method)


def rerun_commands(argv: list[str], names: list[str]) -> list[list[str]]:
    """The same runner on only these tests' files (a second look at tests that may be flaky); empty for runners that
    cannot run single tests this way."""
    if argv[:4] == ["python", "-m", "unittest", "discover"]:  # (names are relative to the start folder: one file each)
        start = argv[argv.index("-s") + 1] if "-s" in argv and argv.index("-s") + 1 < len(argv) else "."
        files = sorted({(test_file(n) or "").rsplit("/", 1)[-1] for n in names} - {""})
        return [["python", "-m", "unittest", "discover", "-s", start, "-p", f] for f in files]
    one = rerun_command(argv, names)
    return [one] if one else []


def rerun_command(argv: list[str], names: list[str]) -> list[str] | None:
    if len(argv) >= 2 and argv[0] in ("flutter", "dart") and argv[1] == "test":
        files = sorted({n.split(": ", 1)[0] for n in names if ".dart: " in n})
        flags = [a for a in argv[2:] if a.startswith("--")]
        return [argv[0], "test", *flags, *files] if files else None
    if argv[:3] == ["python", "-m", "pytest"] or argv[:1] == ["pytest"]:
        ids = [n for n in names if "::" in n]
        return ["python", "-m", "pytest", "-q", *ids] if ids else None
    if argv[:3] == ["python", "-m", "unittest"]:
        dotted = [n for n in names if "." in n and "::" not in n and ": " not in n]
        return ["python", "-m", "unittest", *dotted] if dotted else None
    return None
