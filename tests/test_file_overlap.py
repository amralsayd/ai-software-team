"""Cards that would change the same files wait for each other in a parallel sprint run (app/services/file_overlap.py)."""
import uuid
from pathlib import Path
from types import SimpleNamespace

from app.execution.repo import git
from app.services import file_overlap

FILES = ["lib/src/screens/sc1_splash_screen.dart", "lib/src/design/sc1_tokens.dart", "lib/src/screens/sc4_home.dart",
         "lib/src/app/app_bootstrapper.dart", "lib/src/app/app_router.dart", "lib/main.dart",
         "test/sc1_splash_test.dart", "qa/qa_t337_sc1_test.dart"]


def task(key, title, description="", part=None):
    return SimpleNamespace(id=uuid.uuid4(), key=key, title=title, description=description, part=part,
                           sprint_id=uuid.uuid4())


def test_a_screen_code_or_a_class_name_points_to_its_source_files():
    found = file_overlap.expected("ربط SC1 بـ AppBootstrapper: عرض 1–2 ثانية ثم الانتقال", FILES)
    assert found == {"lib/src/screens/sc1_splash_screen.dart", "lib/src/design/sc1_tokens.dart",
                     "lib/src/app/app_bootstrapper.dart"}  # (tests are not counted: each card writes its own)
    assert file_overlap.expected("نقطة الدخول تبدأ من SC4", FILES) == {"lib/src/screens/sc4_home.dart"}
    assert file_overlap.expected("SC10 screen", FILES) == set()  # (SC1 is not SC10)
    assert file_overlap.expected("Add a settings page", FILES) == set()


def test_test_files_never_count():
    assert all(file_overlap.is_test(p) for p in ["test/a_test.dart", "qa/x.dart", "integration_test/a.dart",
                                                 "tests/test_a.py", "src/a.test.ts", "src/a.spec.js"])
    assert not file_overlap.is_test("lib/src/screens/sc1_splash_screen.dart")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(["init", "--quiet", "-b", "develop"], repo)
    for path in FILES:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("// start\n")
    git(["add", "-A"], repo)
    git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "start"], repo)
    git(["branch", "sprint/SP-3"], repo)
    return repo


def _change(repo: Path, branch: str, paths: list[str]) -> None:
    git(["checkout", "--quiet", "-b", branch, "sprint/SP-3"], repo)
    for path in paths:
        (repo / path).write_text(f"// {branch}\n")
    git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-am", branch], repo)
    git(["checkout", "--quiet", "develop"], repo)


def test_a_card_already_worked_on_counts_the_files_its_branch_changed(tmp_path):
    repo = _repo(tmp_path)
    _change(repo, "task/T-1", ["lib/main.dart", "test/sc1_splash_test.dart"])
    assert file_overlap.changed(repo, "task/T-1", "sprint/SP-3") == {"lib/main.dart"}
    assert file_overlap.changed(repo, "task/T-9", "sprint/SP-3") == set()  # (no branch yet)
    assert set(file_overlap.tracked(repo, "sprint/SP-3")) == set(FILES)


def test_a_card_waits_for_a_working_card_on_the_same_files(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    _change(repo, "task/T-339", ["lib/main.dart"])  # its branch changed main.dart; its text points to SC1
    code = SimpleNamespace(repo=repo, task_branch=lambda key: f"task/{key}")
    from app.services import code_parts
    monkeypatch.setattr(code_parts, "code_for_task", lambda db, t: code)
    db = SimpleNamespace(get=lambda model, _id: SimpleNamespace(key="SP-3"))

    working = [task("T-339", "شاشة خطأ حاجبة على SC1 عند فشل التهيئة")]
    timing = task("T-337", "تطوير توقيت SC1 والانتقال التلقائي")
    assert file_overlap.holder(db, timing, working) == (
        "T-339", ["lib/src/design/sc1_tokens.dart", "lib/src/screens/sc1_splash_screen.dart"])

    entry = task("T-338", "بدء التطبيق من SC4 بعد الفتح الأول", "قراءة علامة الفتح الأول في main")
    assert file_overlap.holder(db, entry, working) is None  # (SC4: other files)

    main = task("T-340", "Wire it in", "")
    assert file_overlap.holder(db, main, working) is None  # (its text points to no file: it starts)
    assert file_overlap.holder(db, timing, []) is None
    other_part = task("T-341", "SC1 on the server", part="api")
    assert file_overlap.holder(db, other_part, working) is None  # (another sub-project's code)
