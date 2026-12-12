import os
import subprocess
from pathlib import Path

from codeintel.application.change_event import _symbol_on_ranges, build_change_event
from codeintel.repository.git_client import get_file_at_commit, read_symbol_at_commit

_ENV = os.environ.copy()
_ENV.update(
    {
        "GIT_AUTHOR_NAME": "Tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "Tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
    }
)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=_ENV)
    return result.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _body(repo: str, commit: str, path: str, fact: dict) -> str:
    content = get_file_at_commit(repo, path, commit)["content"].splitlines()
    start, end = fact["symbol_lines"]
    return "\n".join(content[start - 1 : end])


def _repo(tmp_path: Path, before: str, after: str, name: str = "pair.py") -> tuple[str, str, str]:
    repo = tmp_path / "sample"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    (repo / name).write_text(before, encoding="utf-8")
    parent = _commit(repo, "add symbols")
    (repo / name).write_text(after, encoding="utf-8")
    commit = _commit(repo, "edit second symbol")
    return str(repo), parent, commit


def test_changed_method_is_not_the_other_class(tmp_path: Path) -> None:
    before = "class A:\n    def run(self):\n        return 1\n\nclass B:\n    def run(self):\n        return 2\n"
    after = before.replace("return 2", "return 9")
    repo, parent, commit = _repo(tmp_path, before, after)
    fact = next(item for item in build_change_event(repo, commit, [])["files"] if item["path"] == "pair.py")
    assert fact["symbol"] == "B.run"
    body = _body(repo, commit, "pair.py", fact)
    assert "return 9" in body
    assert "return 1" not in body
    old = read_symbol_at_commit(repo, parent, "pair.py", "B.run")
    new = read_symbol_at_commit(repo, commit, "pair.py", "B.run")
    assert old["found"] is True and "return 2" in old["text"] and "return 1" not in old["text"]
    assert new["found"] is True and "return 9" in new["text"]
    bare = read_symbol_at_commit(repo, commit, "pair.py", "run")
    assert bare["found"] is False
    assert bare["reason"] == "同名符号无法唯一定位"


def test_second_module_function_with_the_same_name(tmp_path: Path) -> None:
    before = "def run():\n    return 1\n\ndef run():\n    return 2\n"
    after = before.replace("return 2", "return 9")
    repo, _parent, commit = _repo(tmp_path, before, after, "dup.py")
    fact = next(item for item in build_change_event(repo, commit, [])["files"] if item["path"] == "dup.py")
    body = _body(repo, commit, "dup.py", fact)
    assert "return 9" in body
    assert "return 1" not in body
    assert read_symbol_at_commit(repo, commit, "dup.py", "run")["found"] is False


def test_rename_and_delete_do_not_attach_to_the_other_symbol(tmp_path: Path) -> None:
    before = "class A:\n    def run(self):\n        return 1\n\nclass B:\n    def run(self):\n        return 2\n"
    renamed = before.replace("class B:\n    def run(self):", "class B:\n    def walk(self):", 1)
    repo, _parent, commit = _repo(tmp_path, before, renamed)
    fact = next(item for item in build_change_event(repo, commit, [])["files"] if item["path"] == "pair.py")
    assert fact["symbol"] == "B.walk"
    assert "def walk" in _body(repo, commit, "pair.py", fact)
    assert "return 1" not in _body(repo, commit, "pair.py", fact)
    gone = read_symbol_at_commit(repo, commit, "pair.py", "B.run")
    assert gone["found"] is False
    assert read_symbol_at_commit(repo, commit, "pair.py", "A.run")["text"].count("return 1") == 1

    deleted = "class A:\n    def run(self):\n        return 1\n"
    repo, parent, commit = _repo(tmp_path / "gone", before, deleted)
    fact = next(item for item in build_change_event(repo, commit, [])["files"] if item["path"] == "pair.py")
    assert fact["symbol"] != "A.run"
    assert read_symbol_at_commit(repo, parent, "pair.py", "B.run")["found"] is True
    assert read_symbol_at_commit(repo, commit, "pair.py", "B.run")["found"] is False
    assert "return 1" in read_symbol_at_commit(repo, commit, "pair.py", "A.run")["text"]


def test_overlapping_duplicate_names_are_not_guessed(tmp_path: Path) -> None:
    repo = tmp_path / "span"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "dup.py").write_text("def run():\n    return 1\n\ndef run():\n    return 2\n", encoding="utf-8")
    commit = _commit(repo, "add both")
    found = _symbol_on_ranges(str(repo), commit, "dup.py", "python", [{"old_start": 1, "old_count": 6, "new_start": 1, "new_count": 6}], use_old=False)
    assert found["found"] is False
    assert found["reason"] == "同名符号无法唯一定位"
