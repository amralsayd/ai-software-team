"""Checks on the tests an agent writes, before they run: traps that make a test hang for minutes are sent back to the
agent at once (a short repair) instead of costing a test run and a bug round.

Flutter: pumpAndSettle() waits until nothing animates, up to 10 minutes of the test clock (about 5 real minutes); with
an endless animation on screen (a spinner, a repeating animation) it never settles. It must be given a short timeout
(its third argument), or pump(duration) used instead.
"""
import re

_CALL = re.compile(r"pumpAndSettle\s*\(")
FIX = ("use pump(const Duration(milliseconds: 300)), or pumpAndSettle(const Duration(milliseconds: 100), "
       "EnginePhase.sendSemanticsUpdate, const Duration(seconds: 5)) with a short timeout")


def _arguments(text: str, start: int) -> str:
    """The text between the call's parentheses (nested ones included)."""
    depth, i = 1, start
    while i < len(text) and depth:
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        i += 1
    return text[start:i - 1]


def _top_level_commas(args: str) -> int:
    depth = count = 0
    for ch in args:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        elif ch == "," and depth == 0:
            count += 1
    return count


def flutter_test_problems(files) -> list[str]:
    """files: the agent's changes (path, action, content). A Dart test that calls pumpAndSettle without a timeout."""
    problems = []
    for change in files:
        path, content = getattr(change, "path", ""), getattr(change, "content", "") or ""
        if getattr(change, "action", "write") != "write" or not path.endswith(".dart"):
            continue
        if not (path.startswith(("test/", "qa/", "integration_test/")) or path.endswith("_test.dart")):
            continue
        lines = [content[:m.start()].count("\n") + 1 for m in _CALL.finditer(content)
                 if _top_level_commas(_arguments(content, m.end())) < 2]
        if lines:
            problems.append(f"{path}: pumpAndSettle without a timeout (line {', '.join(map(str, lines[:5]))}) can wait "
                            f"5 minutes on an endless animation such as a spinner: {FIX}")
    return problems
