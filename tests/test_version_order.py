"""A version applies a sprint's tasks in the order they were merged into it: a task merged after another may have
had its conflicts resolved on top of it (T-337 after T-339), so key order would not apply (app/services/versions.py)."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from app.execution.repo import git
from app.services import versions

G = ["-c", "user.name=t", "-c", "user.email=t@t"]


def _commit(repo: Path, message: str, **files) -> None:
    for name, text in files.items():
        (repo / name).write_text(text)
    git([*G, "add", "-A"], repo)
    git([*G, "commit", "--quiet", "-m", message], repo)


def test_tasks_apply_in_merge_order_and_a_missing_base_is_named(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(["init", "--quiet", "-b", "main"], repo)
    _commit(repo, "start", **{"screen.dart": "a\n"})
    git(["branch", "sprint/SP-3"], repo)
    for key, text in (("T-9", "a\nfrom T-9\n"), ("T-2", "a\nfrom T-9\nfrom T-2 on top of T-9\n")):
        git(["checkout", "--quiet", "-b", f"task/{key}", "sprint/SP-3"], repo)
        _commit(repo, key, **{"screen.dart": text})
        git(["checkout", "--quiet", "sprint/SP-3"], repo)
        git([*G, "merge", "--quiet", "--no-ff", "-m", f"Merge {key} into sprint/SP-3", f"task/{key}"], repo)
    sprint = SimpleNamespace(key="SP-3", created_at=datetime.now(timezone.utc))
    picks = [(k, None, sprint, versions._merge_commit(repo, "SP-3", k)) for k in ("T-2", "T-9")]  # (key order)
    assert [p[0] for p in versions._merge_order(repo, picks)] == ["T-9", "T-2"]
    t2 = versions._merge_commit(repo, "SP-3", "T-2")
    assert versions._merged_before(repo, "SP-3", t2, {"T-2"}) == ["T-9"]
    assert versions._merged_before(repo, "SP-3", t2, {"T-2", "T-9"}) == []
