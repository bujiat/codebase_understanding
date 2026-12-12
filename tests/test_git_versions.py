import os
import subprocess
from pathlib import Path

import pytest

from codeintel.repository.git_client import (
    GitError,
    commit_files,
    commit_patch,
    compare_file,
    read_file_at_commit,
    read_symbol_at_commit,
)

REPO = Path(r"D:\testProject\fullstack\github_repo\mini-swe-agent")
COST = "40fa36522015"
SOURCE = "src/minisweagent/agents/default.py"


def _require_repo() -> None:
    if not REPO.is_dir():
        pytest.skip(f"本地仓库不存在: {REPO}")


@pytest.mark.integration
def test_parent_and_commit_differ() -> None:
    _require_repo()
    parent = read_file_at_commit(str(REPO), COST + "^", SOURCE, start_line=1, max_lines=30)
    current = read_file_at_commit(str(REPO), COST, SOURCE, start_line=1, max_lines=400)
    assert parent["commit_id"] != current["commit_id"]
    assert "cost +=" in current["text"] or "self.cost" in current["text"]


@pytest.mark.integration
def test_commit_files_include_impl_and_test() -> None:
    _require_repo()
    files = {item["path"] for item in commit_files(str(REPO), COST)["files"]}
    assert SOURCE in files
    assert any(path.endswith("test_default.py") for path in files)


@pytest.mark.integration
def test_compare_file_and_symbol() -> None:
    _require_repo()
    compared = compare_file(str(REPO), SOURCE, COST + "^", COST)
    assert compared["before_missing"] is False
    assert "cost" in compared["patch"]
    symbol = read_symbol_at_commit(str(REPO), COST, SOURCE, "DefaultAgent")
    assert symbol["found"] is True
    assert symbol["line_start"] >= 1
    missing = read_symbol_at_commit(str(REPO), COST, SOURCE, "NoSuchSymbol")
    assert missing["found"] is False


@pytest.mark.integration
def test_patch_can_limit_one_file() -> None:
    _require_repo()
    patch = commit_patch(str(REPO), COST, SOURCE, max_lines=80)
    assert SOURCE.split("/")[-1] in patch["patch"] or "cost" in patch["patch"]


@pytest.mark.integration
def test_observe_reads_historical_commit() -> None:
    _require_repo()
    from codeintel.agent.research import _observe

    text = _observe(
        str(REPO),
        {
            "function": {
                "name": "read_symbol_at_commit",
                "arguments": '{"commit":"40fa36522015","file_path":"src/minisweagent/agents/default.py","symbol":"DefaultAgent"}',
            }
        },
        [],
    )
    assert '"found": true' in text


def test_larger_budget_keeps_earlier_tool_results() -> None:
    from codeintel.agent.research import _trim_history

    head = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}]

    def group(marker: str, size: int) -> list[dict]:
        return [
            {"role": "assistant", "content": ""},
            {"role": "tool", "content": marker + ("x" * size)},
        ]

    messages = head + group("FIRST", 4000) + group("SECOND", 4000) + group("THIRD", 11000)
    tight, dropped_tight = _trim_history(messages, 12000)
    wide, dropped_wide = _trim_history(messages, 20000)
    tight_text = str(tight)
    wide_text = str(wide)
    assert "THIRD" in tight_text
    assert "FIRST" not in tight_text
    assert "FIRST" in wide_text
    assert dropped_wide < dropped_tight


def test_tool_budget_stops() -> None:
    from codeintel.agent.research import research_execution

    def always_call(messages, tools):
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "1", "function": {"name": "missing", "arguments": "{}"}}],
        }

    found = research_execution(
        ".",
        "看一次提交",
        complete_fn=always_call,
        max_turns=4,
        max_tool_calls=1,
    )
    assert found.get("incomplete") is True
    assert "调查不完整" in found["text"]


def test_char_budget_stops_before_model() -> None:
    from codeintel.agent.research import research_execution

    def should_not_run(messages, tools):
        raise AssertionError("字符预算用尽后不应再问模型")

    found = research_execution(
        ".",
        "x" * 200,
        complete_fn=should_not_run,
        max_chars=20,
    )
    assert found.get("incomplete") is True
    assert "上下文预算" in found["text"]


def test_bad_line_raises(tmp_path: Path) -> None:
    repo = tmp_path / "sample"
    repo.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Tester",
            "GIT_AUTHOR_EMAIL": "tester@example.com",
            "GIT_COMMITTER_NAME": "Tester",
            "GIT_COMMITTER_EMAIL": "tester@example.com",
        }
    )
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True, env=env)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "a.py"], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "add"], check=True, capture_output=True, env=env)
    with pytest.raises(GitError):
        read_file_at_commit(str(repo), "HEAD", "a.py", start_line=0)
