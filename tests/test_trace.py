import io
import json
from email.message import Message
from pathlib import Path

from codeintel.observe.trace import finish_run, start_run, usage_fields


def _events(root: Path, run_id: str) -> list[dict]:
    path = root / run_id / "trace.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _begin(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE", "on")


def test_usage_is_not_estimated_from_characters() -> None:
    empty = usage_fields(None)
    assert empty["usage_source"] == "unavailable"
    assert empty["cost_source"] == "unavailable"
    assert empty["input_tokens"] is None
    reported = usage_fields({"prompt_tokens": 3, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 1}})
    assert reported["usage_source"] == "provider"
    assert reported["input_tokens"] == 3
    assert reported["cached_tokens"] == 1
    assert reported["cost_source"] == "unavailable"


def test_trace_off_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE", "off")
    assert start_run("analyze-project", "repo", root=tmp_path) == ""
    assert list(tmp_path.iterdir()) == []


def test_request_response_and_redaction(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "full")
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    from codeintel.agent.research import research_execution

    secret = "sk-testdontleakkey99"

    def answer(messages, tools):
        assert tools
        return {"role": "assistant", "content": "一句。\n\n证据 a.py:1\n结论：已回答"}

    try:
        found = research_execution(".", f"看一下 Bearer {secret}", complete_fn=answer, max_turns=2)
        assert found["ok"] is True
        events = _events(tmp_path, run_id)
        call = next(item for item in events if item["type"] == "llm_call")
        assert call["messages_sent"][0]["role"] == "system"
        assert secret not in json.dumps(call, ensure_ascii=False)
        assert "Bearer [redacted]" in call["messages_sent"][1]["content"]
        assert call["response"]["content"].startswith("一句。")
        assert call["usage_source"] == "unavailable"
        assert call["cost_source"] == "unavailable"
        assert call["chars_source"] == "characters"
        assert call["provider"] == "injected"
        assert call["latency_source"] == "monotonic"
        assert isinstance(call["latency_ms"], float)
        names = [item["function"]["name"] for item in call["tool_schemas"]]
        assert "read_file" in names
        iteration = next(item for item in events if item["type"] == "iteration")
        assert iteration["llm_call_id"] == call["call_id"]
        assert iteration["stop_reason"] == "answer"
        text = (tmp_path / run_id / "trace.jsonl").read_text(encoding="utf-8")
        assert secret not in text
        assert "Authorization" not in text
    finally:
        finish_run("ok")


def test_provider_usage_comes_from_response(tmp_path: Path, monkeypatch) -> None:
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    secret = "sk-testdontleakkey99"
    monkeypatch.setattr(
        "codeintel.agent.research.chosen_model",
        lambda: {"name": "demo", "base_url": "https://example.test", "api_key": secret},
    )

    class Response:
        def read(self):
            return json.dumps(
                {
                    "model": "demo-response",
                    "usage": {"prompt_tokens": 11, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 2}},
                    "choices": [{"message": {"role": "assistant", "content": "一句。\n\n证据 a.py:1\n结论：已回答"}}],
                }
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("codeintel.agent.research.urllib.request.urlopen", lambda *args, **kwargs: Response())
    from codeintel.agent.research import research_execution

    try:
        found = research_execution(".", "看一次请求", max_turns=1)
        assert found["ok"] is True
        call = next(item for item in _events(tmp_path, run_id) if item["type"] == "llm_call")
        assert call["provider"] == "example.test"
        assert call["requested_model"] == "demo"
        assert call["response_model"] == "demo-response"
        assert call["usage_source"] == "provider"
        assert call["input_tokens"] == 11
        assert call["output_tokens"] == 5
        assert call["cached_tokens"] == 2
        assert call["cost_source"] == "unavailable"
        assert call["request_parameters"]["temperature"] == 0
        text = (tmp_path / run_id / "trace.jsonl").read_text(encoding="utf-8")
        assert secret not in text
    finally:
        finish_run("ok")


def test_http_error_redacts_key(tmp_path: Path, monkeypatch) -> None:
    import urllib.error

    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    secret = "sk-testdontleakkey99"
    monkeypatch.setattr(
        "codeintel.agent.research.chosen_model",
        lambda: {"name": "demo", "base_url": "https://example.test", "api_key": secret},
    )

    def boom(*args, **kwargs):
        raise urllib.error.HTTPError(
            "https://example.test/chat/completions",
            401,
            "no",
            Message(),
            io.BytesIO(f"bad {secret}".encode()),
        )

    monkeypatch.setattr("codeintel.agent.research.urllib.request.urlopen", boom)
    from codeintel.agent.research import research_execution

    try:
        found = research_execution(".", "看一次失败", max_turns=1)
        assert found["ok"] is False
        assert secret not in found["text"]
        call = next(item for item in _events(tmp_path, run_id) if item["type"] == "llm_call")
        assert call["status"] == "error"
        assert secret not in json.dumps(call, ensure_ascii=False)
    finally:
        finish_run("error")


def test_tool_call_records_result_hash(tmp_path: Path, monkeypatch) -> None:
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    from codeintel.agent.research import research_execution

    def always_call(messages, tools):
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "1", "function": {"name": "missing", "arguments": "{}"}}],
        }

    try:
        found = research_execution(".", "看一次提交", complete_fn=always_call, max_turns=2, max_tool_calls=1)
        assert found["incomplete"] is True
        tool = next(item for item in _events(tmp_path, run_id) if item["type"] == "tool_call")
        assert tool["tool_name"] == "missing"
        assert tool["status"] == "error"
        assert tool["result_hash"]
        assert tool["latency_source"] == "monotonic"
        assert "没有这个工具" in tool["result_summary"]
    finally:
        finish_run("ok")


def test_rejected_answer_is_marked(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "full")
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    from codeintel.application.project_analysis import explain_execution

    def answer(messages, tools):
        return {"role": "assistant", "content": "不是约定格式"}

    try:
        result = explain_execution(".", {"execution_flow": []}, complete_fn=answer)
        assert result["ok"] is False
        events = _events(tmp_path, run_id)
        call = next(item for item in events if item["type"] == "llm_call")
        use = next(item for item in events if item["type"] == "use" and item["name"] == "execution")
        assert "不是约定格式" in call["response"]["content"]
        assert use["kept"] is False
        assert use["agent_run_id"]
        assert "没有采用" in use["reason"]
        assert use["stage_id"] == next(item["stage_id"] for item in events if item.get("stage_name") == "execution")
    finally:
        finish_run("ok")


def test_static_stages_without_model(tmp_path: Path, monkeypatch) -> None:
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    monkeypatch.setattr("codeintel.application.project_analysis.model_is_set", lambda: False)
    monkeypatch.setattr("codeintel.application.project_analysis.read_project_manifest", lambda path: {})
    monkeypatch.setattr("codeintel.application.project_analysis.analyze_project_structure", lambda path: {})
    monkeypatch.setattr(
        "codeintel.application.project_analysis.build_entry_graph",
        lambda *args, **kwargs: {"architecture": {}, "parts": [], "modules": []},
    )
    monkeypatch.setattr("codeintel.application.project_analysis._design_changes", lambda *args, **kwargs: [])
    monkeypatch.setattr("codeintel.application.project_analysis._history_events", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        "codeintel.application.project_analysis.build_analysis_document",
        lambda *args, **kwargs: {"unknowns": []},
    )
    monkeypatch.setattr(
        "codeintel.application.project_analysis.format_user_project_analysis",
        lambda *args, **kwargs: "# 报告\n",
    )
    monkeypatch.setattr("codeintel.application.project_analysis.build_project_context", lambda *args, **kwargs: {})
    from codeintel.application.project_analysis import run_project_analysis

    try:
        result = run_project_analysis("repo", {"commit_id": "abc"})
        assert result["markdown"] == "# 报告\n"
        names = [item["stage_name"] for item in _events(tmp_path, run_id) if item["type"] == "stage_start"]
        assert names == [
            "manifest",
            "structure",
            "entry_graph",
            "design_changes",
            "history",
            "description",
            "motive",
            "execution",
            "report",
        ]
        uses = [item for item in _events(tmp_path, run_id) if item["type"] == "use"]
        assert {item["name"] for item in uses} == {"description", "motive", "execution"}
        assert all(item["kept"] is False and item["reason"] == "模型未配置" for item in uses)
    finally:
        finish_run("ok")


def test_log_failure_does_not_fail_research(tmp_path: Path, monkeypatch) -> None:
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    trace = tmp_path / run_id / "trace.jsonl"
    if trace.exists():
        trace.unlink()
    trace.mkdir()
    from codeintel.agent.research import research_execution

    def answer(messages, tools):
        return {"role": "assistant", "content": "一句。\n\n证据 a.py:1\n结论：已回答"}

    try:
        found = research_execution(".", "看一下", complete_fn=answer, max_turns=1)
        assert found["ok"] is True
    finally:
        finish_run("ok")


def _answer(messages, tools):
    return {"role": "assistant", "content": "一句。\n\n证据 a.py:1\n结论：已回答"}


def test_trace_off_does_not_write_a_context_log(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEINTEL_TRACE", "off")
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "full")
    from codeintel.agent.research import research_execution

    marker = "PROMPT_BODY_SHOULD_NOT_BE_LOGGED_" + ("x" * 80)
    found = research_execution(".", marker, complete_fn=_answer, max_turns=1)
    assert found["ok"] is True
    assert found["context_log"] == ""
    assert not (tmp_path / "logs").exists()
    assert not (tmp_path / ".runs").exists()
    dumped = "".join(path.read_text(encoding="utf-8", errors="ignore") for path in tmp_path.rglob("*") if path.is_file())
    assert marker not in dumped


def test_content_off_omits_prompt_and_source(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "off")
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    from codeintel.agent.research import research_execution

    marker = "FULL_SOURCE_LINE_def secret_function(): return 1_" + ("q" * 40)
    try:
        research_execution(".", marker, complete_fn=_answer, max_turns=1)
        text = (tmp_path / run_id / "trace.jsonl").read_text(encoding="utf-8")
        assert marker not in text
        assert "FULL_SOURCE_LINE_" not in text
    finally:
        finish_run("ok")


def test_summary_does_not_store_the_whole_message(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "summary")
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    from codeintel.agent.research import research_execution

    body = "SUMMARY_HEAD_" + ("n" * 700) + "SUMMARY_TAIL_MARKER"
    try:
        research_execution(".", body, complete_fn=_answer, max_turns=1)
        text = (tmp_path / run_id / "trace.jsonl").read_text(encoding="utf-8")
        assert "SUMMARY_HEAD_" in text
        assert "SUMMARY_TAIL_MARKER" not in text
        assert body not in text
    finally:
        finish_run("ok")


def test_full_mode_records_the_prompt(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "full")
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    from codeintel.agent.research import research_execution

    marker = "FULL_MODE_PROMPT_MARKER"
    try:
        research_execution(".", marker, complete_fn=_answer, max_turns=1)
        text = (tmp_path / run_id / "trace.jsonl").read_text(encoding="utf-8")
        assert marker in text
    finally:
        finish_run("ok")


def test_configured_secret_is_redacted(tmp_path: Path, monkeypatch) -> None:
    secret = "env-secret-value-42"
    monkeypatch.setenv("CODEINTEL_MODEL_API_KEY", secret)
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", "full")
    _begin(tmp_path, monkeypatch)
    run_id = start_run("analyze-project", "repo", root=tmp_path)
    from codeintel.agent.research import research_execution

    try:
        research_execution(".", f"密钥是 {secret}，还有 Bearer {secret}", complete_fn=_answer, max_turns=1)
        text = (tmp_path / run_id / "trace.jsonl").read_text(encoding="utf-8")
        assert secret not in text
        assert "[redacted]" in text
    finally:
        finish_run("ok")
