import tempfile
from pathlib import Path

import pytest

from codeintel.application.project_evolution import run_project_evolution
from codeintel.indexing.evolution_summary import build_evolution_document, format_evolution_report
from codeintel.repository.git_client import get_repository_info


@pytest.mark.integration
def test_evolution_report_mini() -> None:
    repo = r"D:\testProject\fullstack\github_repo\mini-swe-agent"
    if not Path(repo).is_dir():
        pytest.skip(f"本地仓库不存在: {repo}")
    info = get_repository_info(repo)
    result = run_project_evolution(repo, info, use_llm=False)
    text = result["markdown"]
    assert "项目演进" in text
    assert "## 分析范围" in text
    assert "## 项目介绍" in text
    assert "## 演进概览" in text
    assert "## 重要变更事件" in text
    assert "## 演进主题" not in text
    assert "## 分析限制" in text
    assert "当前版本的执行步骤" not in text
    assert "README" not in text
    assert "任务交给代理" not in text
    assert "设计动机" in text
    doc = result["document"]
    window = doc.get("evolution_window") or {}
    assert doc.get("deep_events")
    assert window.get("commit_count", 0) >= 10
    assert "unknowns" in doc


@pytest.mark.integration
def test_evolution_json_roundtrip() -> None:
    repo = r"D:\testProject\fullstack\github_repo\mini-swe-agent"
    if not Path(repo).is_dir():
        pytest.skip(f"本地仓库不存在: {repo}")
    info = get_repository_info(repo)
    result = run_project_evolution(repo, info, commit="40fa36522015", use_llm=False)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "evo.md"
        path.write_text(result["markdown"], encoding="utf-8")
        assert "指定提交" not in path.read_text(encoding="utf-8")


if __name__ == "__main__":
    test_evolution_report_mini()
    test_evolution_json_roundtrip()
    print("ok")