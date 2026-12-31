"""The project folder's layout: simple while the project has one sub-project, expanded when it gets a second.

    simple (one sub-project)              expanded (two or more)
    <project>/                            <project>/
      CLAUDE.md, AGENTS.md                  CLAUDE.md, AGENTS.md      the whole project: overview, map, its knowledge
      docs/, .agent/                        docs/, .agent/            requirements, contracts, the whole sprint, ...
      analysis/, releases/                  analysis/, releases/
      source/      (its Git repository)     <sub-project>/            one folder per sub-project, self-contained:
                                              source/                 its Git repository
                                              docs/, .agent/          its architecture, database, standards, ...
                                              CLAUDE.md, AGENTS.md

Nothing advanced exists in advance. When a second sub-project is added, expand() moves the first one's code
(source/ -> <first>/source/, with all its history, branches and tags) and the generated files follow it; the
platform's model is the same in both layouts (a project always has one or more sub-projects).
"""
import logging
from pathlib import Path

log = logging.getLogger(__name__)


def source_path(base: Path, folder: str) -> Path:
    """Where a sub-project's Git repository is: <project>/source (simple) or <project>/<folder>/source (expanded)."""
    return base / folder / "source" if folder else base / "source"


def _move_repository(old: Path, new: Path, base: Path) -> None:
    new.parent.mkdir(parents=True, exist_ok=True)
    old.rename(new)
    for gitfile in base.glob(".worktrees/*/*/*/.git"):  # worktrees in the folder point at the repository by path
        text = gitfile.read_text()
        if f"{old}/" in text:
            gitfile.write_text(text.replace(f"{old}/", f"{new}/", 1))


def expand(base: Path, first_folder: str) -> bool:
    """The first sub-project gets its own folder: source/ -> <first_folder>/source/. True when something moved."""
    old, new = base / "source", source_path(base, first_folder)
    if not old.is_dir() or new.exists():
        return False
    _move_repository(old, new, base)
    log.info("%s: expanded the layout, the first sub-project's code is now in %s", base, new)
    return True


def migrate_older_layout(base: Path, folders: list[str]) -> None:
    """Projects with sub-projects made before this layout kept them in source/<folder>/: each moves to
    <folder>/source/."""
    for folder in folders:
        old, new = base / "source" / folder, source_path(base, folder)
        if folder and (old / ".git").exists() and not new.exists():
            try:
                _move_repository(old, new, base)
            except OSError:
                log.exception("Could not move %s to %s", old, new)
    leftover = base / "source"
    if folders and all(folders) and leftover.is_dir() and not any(leftover.iterdir()):
        leftover.rmdir()
