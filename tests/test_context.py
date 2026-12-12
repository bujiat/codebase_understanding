import difflib
import hashlib
import json
from pathlib import Path

from codeintel.agent.research import _HISTORY_MAX_CHARS, _trim_history, assemble_context, research_execution
from codeintel.application.event_investigate import _VERSIONED, investigate_events
from codeintel.application.project_analysis import execution_packet
from codeintel.observe.trace import diff_messages, finish_run, start_run

FIXTURE = Path(__file__).parent / "fixtures" / "context_repo"
SNAPSHOTS = Path(__file__).parent / "snapshots"


def _events(root: Path, run_id: str) -> list[dict]:
    path = root / run_id / "trace.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _check_snapshot(directory: Path, name: str, text: str) -> None:
    """快照不一致时只报 diff，不写回文件。"""
    body_path = directory / f"{name}.txt"
    hash_path = directory / f"{name}.sha256"
    expected = body_path.read_text(encoding="utf-8")
    actual_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if expected != text:
        diff = "\n".join(
            difflib.unified_diff(
                expected.splitlines(),
                text.splitlines(),
                fromfile=f"{name}.txt",
                tofile="actual",
                lineterm="",
            )
        )
        raise AssertionError(f"快照 {name} 已变化，不会自动覆盖。\n{diff}")
    assert hash_path.read_text(encoding="utf-8").strip() == actual_hash


def test_assemble_context_keeps_roles_and_task() -> None:
    plain = assemble_context("系统提示", "当前任务", "")
    assert [item["role"] for item in plain] == ["system", "user"]
    assert plain[0]["content"] == "系统提示"
    assert "<task>" in plain[1]["content"]
    assert "当前任务" in plain[1]["content"]
    assert "<retrieved>" not in plain[1]["content"]
    located = assemble_context("系统提示", "当前任务", "文件 a.py:1")
    assert "不能直接当作证据" in located[1]["content"]
    assert all(item["role"] in {"system", "user", "assistant", "tool"} for item in located)


def test_assemble_context_matches_snapshot() -> None:
    messages = assemble_context("系统提示", "当前任务", "文件 a.py:1")
    body = json.dumps(messages, ensure_ascii=False, indent=2) + "\n"
    _check_snapshot(SNAPSHOTS, "assemble_context", body)


def test_snapshot_mismatch_does_not_overwrite(tmp_path: Path) -> None:
    body = (SNAPSHOTS / "assemble_context.txt").read_text(encoding="utf-8")
    (tmp_path / "assemble_context.txt").write_text(body, encoding="utf-8")
    (tmp_path / "assemble_context.sha256").write_text(
        (SNAPSHOTS / "assemble_context.sha256").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    try:
        _check_snapshot(tmp_path, "assemble_context", "已经不同\n")
    except AssertionError as exc:
        assert "不会自动覆盖" in str(exc)
        assert "-  {" in str(exc) or "系统提示" in str(exc)
    else:
        raise AssertionError("快照变化时应该失败")
    assert (tmp_path / "assemble_context.txt").read_text(encoding="utf-8") == body


def test_trim_history_keeps_prompt_and_latest_group() -> None:
    messages = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": "OLD"},
        {"role": "tool", "content": "T" * (_HISTORY_MAX_CHARS + 10)},
        {"role": "assistant", "content": "NEW"},
        {"role": "tool", "content": "recent"},
    ]
    kept, dropped = _trim_history(messages)
    assert dropped == 1
    assert [item["content"] for item in kept[:2]] == ["S", "U"]
    assert kept[-1]["content"] == "recent"
    assert all(item.get("content") != "OLD" for item in kept)


def test_execution_packet_matches_fixture_and_snapshot() -> None:
    source = (FIXTURE / "agent.py").read_text(encoding="utf-8").splitlines()
    text, covered = execution_packet(
        str(FIXTURE),
        {"execution_flow": [{"name": "Agent.run", "path": "agent.py", "line": 2, "calls": []}]},
    )
    assert covered
    assert all(path == "agent.py" for path, _line in covered)
    for path, line in covered:
        assert source[line - 1] in text
    assert "def run" in text
    assert "other_repo" not in text
    _check_snapshot(SNAPSHOTS, "execution_packet", text)


def test_diff_reports_removed_history(monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "off")
    shared_tail = [
        {"role": "assistant", "content": "NEW"},
        {"role": "tool", "content": "recent"},
    ]
    previous = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": "OLD"},
        {"role": "tool", "content": "old-tool"},
        *shared_tail,
    ]
    current = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
        *shared_tail,
    ]
    diff = diff_messages(previous, current)
    assert [item["role"] for item in diff["removed"]] == ["assistant", "tool"]
    assert diff["added"] == []
    assert diff["changed"] == []
    edited = diff_messages(previous[:2], [previous[0], {"role": "user", "content": "别的任务"}])
    assert edited["added"] == []
    assert edited["removed"] == []
    assert edited["changed"][0]["role"] == "user"


def test_event_context_uses_history_tools_only(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE", "on")
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "off")
    start_run("analyze-evolution", "repo", root=tmp_path)
    seen: dict = {}

    def capture(messages, tools):
        seen["messages"] = messages
        seen["tools"] = [item["function"]["name"] for item in tools]
        return {"role": "assistant", "content": "不是 json"}

    event = {
        "commit_id": "abc123def4567890",
        "parent": "parent111111111",
        "files": [{"path": "agent.py"}],
    }
    analysis = {
        "evidence": {"path": "agent.py", "symbol": "run", "grain": "", "uncertainty": ""},
        "step": "Agent.run",
        "unknowns": [],
    }
    try:
        investigate_events(str(FIXTURE), [event], [analysis], complete_fn=capture)
    finally:
        finish_run("ok")
    assert [item["role"] for item in seen["messages"][:2]] == ["system", "user"]
    user = seen["messages"][1]["content"]
    assert "<task>" in user
    assert "abc123def456" in user
    assert "parent111111111" in user
    assert "agent.py" in user
    assert set(seen["tools"]) == set(_VERSIONED)
    assert "read_file" not in seen["tools"]
    assert "search_code" not in seen["tools"]


def test_second_turn_diff_adds_tool_result(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE", "on")
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "summary")
    run_id = start_run("analyze-project", str(FIXTURE), root=tmp_path)
    calls = {"n": 0}

    def answer(messages, tools):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "1", "function": {"name": "read_file", "arguments": '{"file_path":"agent.py"}'}}],
            }
        return {"role": "assistant", "content": "一句。\n\n证据 agent.py:2\n结论：已回答"}

    try:
        found = research_execution(
            str(FIXTURE),
            "看 run",
            question="系统",
            complete_fn=answer,
            max_turns=3,
            max_tool_calls=2,
            tool_names=["read_file"],
        )
        assert found["ok"] is True
        events = _events(tmp_path, run_id)
        iterations = [item for item in events if item["type"] == "iteration"]
        first = next(item for item in iterations if item["iteration"] == 1)
        second = next(item for item in iterations if item["iteration"] == 2)
        assert [item["role"] for item in first["context_diff"]["added"]] == ["system", "user"]
        assert "tool" in [item["role"] for item in second["context_diff"]["added"]]
        tool = next(item for item in events if item["type"] == "tool_call")
        assert tool["arguments"]["file_path"] == "agent.py"
        assert "def run" in tool["result_summary"]
        assert tool["result_hash"]
    finally:
        finish_run("ok")


def test_summary_drops_the_tail_and_off_drops_the_text(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE", "on")
    task = "HEAD-MARKER " + ("x" * 600) + " TAIL-MARKER"

    def answer(messages, tools):
        return {"role": "assistant", "content": "一句。\n\n证据 a.py:1\n结论：已回答"}

    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "summary")
    summary_id = start_run("analyze-project", "repo", root=tmp_path)
    try:
        research_execution(".", task, question="系统", complete_fn=answer, max_turns=1)
        call = next(item for item in _events(tmp_path, summary_id) if item["type"] == "llm_call")
        preview = call["messages_sent"][1]["content"]["preview"]
        assert "HEAD-MARKER" in preview
        assert "TAIL-MARKER" not in preview
        assert call["chars_source"] == "characters"
        assert call["usage_source"] == "unavailable"
        assert call["input_tokens"] is None
    finally:
        finish_run("ok")

    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "off")
    off_id = start_run("analyze-project", "repo", root=tmp_path)
    try:
        research_execution(".", task, question="系统", complete_fn=answer, max_turns=1)
        call = next(item for item in _events(tmp_path, off_id) if item["type"] == "llm_call")
        content = call["messages_sent"][1]["content"]
        assert "preview" not in content
        assert content["sha256"]
        dumped = json.dumps(call["messages_sent"], ensure_ascii=False)
        assert "HEAD-MARKER" not in dumped
        assert "TAIL-MARKER" not in dumped
    finally:
        finish_run("ok")

    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "full")
    full_id = start_run("analyze-project", "repo", root=tmp_path)
    try:
        research_execution(".", task, question="系统", complete_fn=answer, max_turns=1)
        call = next(item for item in _events(tmp_path, full_id) if item["type"] == "llm_call")
        assert isinstance(call["messages_sent"][1]["content"], str)
        assert "TAIL-MARKER" in call["messages_sent"][1]["content"]
    finally:
        finish_run("ok")
