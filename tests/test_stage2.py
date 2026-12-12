import os
import subprocess
import time
from pathlib import Path

from codeintel.agent.research import (
    _history_limit,
    _message_chars,
    _trim_history,
    complete_chat,
    research_execution,
)
from codeintel.repository.git_client import GitError, _run_git, bind_deadline, compare_file, prepare_repo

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


def _tool(call_id: str = "1") -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": call_id, "function": {"name": "missing", "arguments": "{}"}}],
    }


def test_small_budget_caps_history() -> None:
    messages = [
        {"role": "system", "content": "S" * 100},
        {"role": "user", "content": "U" * 100},
        {"role": "assistant", "content": "old"},
        {"role": "tool", "tool_call_id": "0", "content": "OLD" * 1000},
        {"role": "assistant", "content": "a", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": "T" * 5000},
    ]
    limit = _history_limit(messages, 1000)
    assert limit < 12000
    kept, _dropped = _trim_history(messages, limit)
    assert _message_chars(kept) <= 1000
    assert kept[0]["content"] == "S" * 100
    assert kept[1]["content"] == "U" * 100
    assert "OLD" not in "".join(str(item.get("content") or "") for item in kept)


def test_oversized_tool_result_stays_paired() -> None:
    messages = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call-9", "function": {"name": "read"}}]},
        {"role": "tool", "tool_call_id": "call-9", "content": "Z" * 5000},
    ]
    kept, dropped = _trim_history(messages, 80)
    assert _message_chars(kept) <= len("S") + len("U") + 80
    assert kept[2]["tool_calls"][0]["id"] == "call-9"
    assert kept[3]["role"] == "tool"
    assert kept[3]["tool_call_id"] == "call-9"
    assert len(kept[3]["content"]) < 5000
    assert dropped >= 1
    assert "上下文已截断" in kept[3]["content"]


def test_rounds_drop_older_history_first() -> None:
    messages = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": "old"},
        {"role": "tool", "tool_call_id": "a", "content": "OLD" * 40},
        {"role": "assistant", "content": "new"},
        {"role": "tool", "tool_call_id": "b", "content": "NEW"},
    ]
    kept, dropped = _trim_history(messages, 20)
    text = "".join(str(item.get("content") or "") for item in kept)
    assert "NEW" in text
    assert "OLD" not in text
    assert dropped >= 1
    assert [item["role"] for item in kept[:2]] == ["system", "user"]


def test_last_tool_can_be_summarized() -> None:
    calls = {"n": 0}

    def answer(messages, tools):
        calls["n"] += 1
        if not tools:
            return {"role": "assistant", "content": "结论：已总结"}
        return _tool()

    found = research_execution(".", "任务", complete_fn=answer, max_turns=1, max_tool_calls=1)
    assert found["ok"] is True
    assert "已总结" in found["text"]
    assert len(found["tool_trace"]) == 1
    assert calls["n"] == 2


def test_summary_cannot_call_more_tools() -> None:
    def answer(messages, tools):
        return _tool("again" if not tools else "first")

    found = research_execution(".", "任务", complete_fn=answer, max_turns=1, max_tool_calls=1)
    assert found["incomplete"] is True
    assert len(found["tool_trace"]) == 1
    assert found["tool_trace"][0]["name"] == "missing"


def test_failed_summary_keeps_tool_evidence() -> None:
    def answer(messages, tools):
        if not tools:
            return {"role": "assistant", "content": ""}
        return _tool()

    found = research_execution(".", "任务", complete_fn=answer, max_turns=1, max_tool_calls=1)
    assert found["incomplete"] is True
    assert found["tool_trace"][0]["status"] == "error"


def test_tool_budget_and_turn_budget_are_separate() -> None:
    calls = {"n": 0}

    def always(messages, tools):
        calls["n"] += 1
        if not tools:
            return {"role": "assistant", "content": "总结"}
        return _tool(str(calls["n"]))

    limited_tools = research_execution(".", "任务", complete_fn=always, max_turns=5, max_tool_calls=1)
    assert limited_tools["ok"] is True
    assert len(limited_tools["tool_trace"]) == 1

    calls["n"] = 0
    limited_turns = research_execution(".", "任务", complete_fn=always, max_turns=2, max_tool_calls=10)
    assert limited_turns["ok"] is True
    assert len(limited_turns["tool_trace"]) == 2
    assert calls["n"] == 3


def test_http_timeout_uses_remaining_time(monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_MODEL_NAME", "m")
    monkeypatch.setenv("CODEINTEL_MODEL_BASE_URL", "http://example.test")
    monkeypatch.setenv("CODEINTEL_MODEL_API_KEY", "k")
    seen = {}

    def fake_open(request, timeout=None):
        seen["timeout"] = timeout
        raise TimeoutError("slow")

    monkeypatch.setattr("codeintel.agent.research.urllib.request.urlopen", fake_open)
    bind_deadline(time.monotonic() + 0.4)
    from codeintel.agent.research import _deadline_at

    monkeypatch.setattr("codeintel.agent.research._deadline_at", time.monotonic() + 0.4)
    try:
        complete_chat([{"role": "user", "content": "hi"}], [])
    except Exception as exc:
        assert "执行时间上限" in str(exc)
    else:
        raise AssertionError("超时应该失败")
    assert seen["timeout"] <= 0.4
    monkeypatch.setattr("codeintel.agent.research._deadline_at", None)
    bind_deadline(None)


def test_git_subprocess_timeout_is_bounded(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "sample"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _commit(repo, "add")
    seen = {}
    real = subprocess.run

    def spy(*args, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        return real(*args, **kwargs)

    monkeypatch.setattr("codeintel.repository.git_client.subprocess.run", spy)
    bind_deadline(time.monotonic() + 2)
    _run_git(repo, "rev-parse", "HEAD")
    assert seen["timeout"] <= 2
    bind_deadline(None)


def test_empty_file_is_not_missing(tmp_path: Path) -> None:
    repo = tmp_path / "sample"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "empty.txt").write_text("", encoding="utf-8")
    (repo / "note.txt").write_text("hello\n", encoding="utf-8")
    parent = _commit(repo, "add files")
    (repo / "empty.txt").write_text("", encoding="utf-8")
    (repo / "fresh.txt").write_text("", encoding="utf-8")
    note = repo / "note.txt"
    note.unlink()
    child = _commit(repo, "empty add and delete")
    same = compare_file(str(repo), "empty.txt", parent, child)
    assert same["before"] == ""
    assert same["before_missing"] is False
    assert same["after_missing"] is False
    added = compare_file(str(repo), "fresh.txt", parent, child)
    assert added["before_missing"] is True
    assert added["after"] == ""
    assert added["after_missing"] is False
    removed = compare_file(str(repo), "note.txt", parent, child)
    assert removed["before_missing"] is False
    assert removed["before"] == "hello\n" or removed["before"] == "hello"
    assert removed["after_missing"] is True
    absent = compare_file(str(repo), "nope.txt", parent, child)
    assert absent["before_missing"] is True
    assert absent["after_missing"] is True


def test_clone_directories_do_not_collide(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_CLONE_ROOT", str(tmp_path / "cache"))
    source = (Path(__file__).parents[1] / "src" / "codeintel" / "repository" / "git_client.py").read_text(encoding="utf-8")
    assert "D:\\testProject" not in source

    def origin(name: str) -> Path:
        work = tmp_path / name
        work.mkdir()
        _git(work, "init", "-b", "main")
        (work / "a.txt").write_text(name + "\n", encoding="utf-8")
        _commit(work, "add")
        bare = tmp_path / f"{name}.git"
        _git(work, "clone", "--bare", str(work), str(bare))
        return bare

    first = origin("alpha")
    second = origin("beta")
    cloned_a = Path(prepare_repo(str(first)))
    cloned_b = Path(prepare_repo(str(second)))
    assert cloned_a != cloned_b
    assert (cloned_a / ".git").exists()
    again = Path(prepare_repo(str(first)))
    assert again == cloned_a
    _git(cloned_a, "remote", "set-url", "origin", str(second))
    try:
        prepare_repo(str(first))
    except GitError as exc:
        assert "远程地址不一致" in str(exc)
    else:
        raise AssertionError("远程不一致时不能返回已有目录")
