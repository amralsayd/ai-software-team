"""Test commands that could not start for a reason that is not the code's, and the image a command runs in."""
from app.execution import policy

UNITTEST = ["python", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-p", "test_*.py", "-v"]


def test_unittest_top_level_option_is_dropped_when_tests_is_not_a_package(tmp_path):
    (tmp_path / "tests").mkdir()
    assert policy.fit_test_command(UNITTEST, tmp_path) == ["python", "-m", "unittest", "discover", "-s", "tests",
                                                           "-p", "test_*.py", "-v"]
    (tmp_path / "tests" / "__init__.py").write_text("")
    assert policy.fit_test_command(UNITTEST, tmp_path) == UNITTEST  # a package: it works as written
    assert policy.fit_test_command(["node", "--test"], tmp_path) == ["node", "--test"]


def test_the_fixed_command_really_runs(tmp_path):
    import subprocess
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n"
                                                  "    def test_ok(self):\n        self.assertTrue(True)\n")
    broken = subprocess.run(UNITTEST, cwd=tmp_path, capture_output=True, text=True)
    assert broken.returncode != 0 and "not importable" in broken.stderr
    fixed = subprocess.run(policy.fit_test_command(UNITTEST, tmp_path), cwd=tmp_path, capture_output=True, text=True)
    assert fixed.returncode == 0, fixed.stderr


def test_javascript_tools_run_in_the_node_image():
    for program in ("node", "npm", "npx", "pnpm", "yarn"):
        assert policy.sandbox_image([program, "--test"], "python:3.12-slim", "node:26-slim") == "node:26-slim"
    assert policy.sandbox_image(["python", "-m", "unittest"], "python:3.12-slim", "node:26-slim") == "python:3.12-slim"


def test_each_test_gets_its_own_time_limit():
    assert policy.with_test_timeout(["flutter", "test"], 60) == ["flutter", "test", "--timeout=60s"]
    assert policy.with_test_timeout(["flutter", "test", "test/a_test.dart", "--no-pub"], 60) == [
        "flutter", "test", "--timeout=60s", "test/a_test.dart", "--no-pub"]
    assert policy.with_test_timeout(["dart", "test"], 30) == ["dart", "test", "--timeout=30s"]
    assert policy.with_test_timeout(["node", "--test", "tests/"], 60) == ["node", "--test", "--test-timeout=60000", "tests/"]
    for kept in (["flutter", "test", "--timeout=5m"], ["flutter", "test", "--timeout", "2m"],
                 ["node", "--test", "--test-timeout=1000"], ["python", "-m", "unittest"], ["flutter", "build", "apk"]):
        assert policy.with_test_timeout(kept, 60) == kept  # its own limit, or not a test run
    assert policy.with_test_timeout(["flutter", "test"], 0) == ["flutter", "test"]  # turned off
