import tempfile
from pathlib import Path

from codeintel.application.project_analysis import _accept_answer
from codeintel.indexing.project_summary import align_markdown_citations, line_problems


def test_line_inside_file() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "a.py").write_text("one\ntwo\n", encoding="utf-8")
        assert line_problems(str(root), "看 a.py:2") == []
        assert line_problems(str(root), "看 a.py:9") == ["a.py:9 超出文件 2 行"]
        assert line_problems(str(root), "看 missing.py:1") == ["missing.py:1 文件不存在"]


def test_markdown_citation_must_match_the_line(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text("# Title\n\nWe now ask: simpler\n\n- **Widely adopted**: Used by Meta\n", encoding="utf-8")
    shifted = "作者说明：简单很多。README.md:2 `We now ask: simpler`"
    assert align_markdown_citations(str(tmp_path), shifted) == "作者说明：简单很多。README.md:3 `We now ask: simpler`"
    moved = "作者说明：被很多公司采用。README.md:3 `Widely adopted`"
    assert "README.md:5" in align_markdown_citations(str(tmp_path), moved)
    missing = "作者说明：没有这句。README.md:3 `not in this file`"
    assert "原文对不上" in align_markdown_citations(str(tmp_path), missing)
    matched = "作者说明：提出问题。README.md:3 `We now ask: simpler`"
    assert align_markdown_citations(str(tmp_path), matched) == matched


def test_identifier_dots_are_not_sentence_ends() -> None:
    text = (
        "作者在 README 写下动机，见 `subprocess.run` 和 `__init__.py`。\n\n"
        "README.md:21\n"
        "结论：作者说明\n"
    )
    assert _accept_answer(text, {"结论：作者说明", "结论：未知"})
    long = "One. Two. Three.\n\nREADME.md:1\n结论：作者说明\n"
    assert not _accept_answer(long, {"结论：作者说明"})


if __name__ == "__main__":
    test_line_inside_file()
    print("ok")
