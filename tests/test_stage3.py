from pathlib import Path

from codeintel.indexing.file_indexer import list_source_files
from codeintel.indexing.project_summary import (
    analyze_project_structure,
    format_structure_report,
    normalize_citations,
)


def test_python_symbols_are_indexed_when_docs_outnumber_python(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    for index in range(3):
        (docs / f"note{index}.md").write_text(f"# note {index}\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("class Widget:\n    def run(self):\n        return 1\n", encoding="utf-8")

    summary = analyze_project_structure(str(tmp_path))
    assert summary["primary_language"] == "markdown"
    assert summary["python_file_count"] == 1
    assert summary["index_coverage"] == 1.0
    assert summary["class_count"] == 1
    assert summary["sample_classes"][0]["name"] == "Widget"

    info = {"path": str(tmp_path), "commit_id": "abc", "branch": "main"}
    text = format_structure_report(info, summary)
    assert "Widget" in text
    assert "主语言不是 Python，未做符号索引" not in text


def test_repo_without_python_skips_symbol_index(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("# a\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("# b\n", encoding="utf-8")
    summary = analyze_project_structure(str(tmp_path))
    assert summary["python_file_count"] == 0
    assert summary["index_coverage"] is None
    assert "class_count" not in summary
    info = {"path": str(tmp_path), "commit_id": "abc", "branch": "main"}
    text = format_structure_report(info, summary)
    assert "没有 Python 文件，未做符号索引" in text


def test_noise_dirs_dotenv_and_gitignore_are_left_out(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src" / ".env").write_text("KEY=1\n", encoding="utf-8")
    (tmp_path / ".env").write_text("KEY=1\n", encoding="utf-8")
    (tmp_path / "kept.md").write_text("# ok\n", encoding="utf-8")
    for folder in (".git", ".runs", "logs", "caches", "build"):
        target = tmp_path / folder
        target.mkdir()
        (target / "noise.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope\n", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "secret.txt").write_text("nope\n", encoding="utf-8")
    (tmp_path / "drafts").mkdir()
    (tmp_path / "drafts" / "note.md").write_text("# n\n", encoding="utf-8")
    (tmp_path / "debug.log").write_text("log\n", encoding="utf-8")
    (tmp_path / "pkg" / "debug.log").write_text("log\n", encoding="utf-8")
    (tmp_path / "root_only.txt").write_text("root\n", encoding="utf-8")
    (tmp_path / "pkg" / "root_only.txt").write_text("kept\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text(
        "# comment\n\nsecret.txt\ndrafts/\n*.log\n/root_only.txt\n",
        encoding="utf-8",
    )

    paths = {item["path"] for item in list_source_files(str(tmp_path))}
    assert "src/app.py" in paths
    assert "kept.md" in paths
    assert "pkg/root_only.txt" in paths
    assert ".gitignore" in paths
    for banned in (
        ".git/noise.py",
        ".runs/noise.py",
        "logs/noise.py",
        "caches/noise.py",
        "build/noise.py",
        ".env",
        "src/.env",
        "secret.txt",
        "pkg/secret.txt",
        "drafts/note.md",
        "debug.log",
        "pkg/debug.log",
        "root_only.txt",
    ):
        assert banned not in paths, banned


def test_short_name_does_not_resolve_into_ignored_dirs(tmp_path: Path) -> None:
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    assert normalize_citations(str(tmp_path), "见 app.py:1") == "见 src/app.py:1"
