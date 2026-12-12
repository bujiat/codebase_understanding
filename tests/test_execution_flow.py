from functools import lru_cache
from pathlib import Path

import pytest

from codeintel.indexing.entry_graph import build_entry_graph
from codeintel.indexing.project_summary import read_project_manifest

REPO = Path(r"D:\testProject\fullstack\github_repo\mini-swe-agent")
pytestmark = pytest.mark.integration


@lru_cache(maxsize=1)
def _flow():
    if not REPO.is_dir():
        pytest.skip(f"本地仓库不存在: {REPO}")
    graph = build_entry_graph(str(REPO), read_project_manifest(str(REPO)))
    flow = graph.get("execution_flow") or []
    assert flow, "execution_flow 为空"
    return flow


def _step(flow, suffix):
    return next(item for item in flow if str(item.get("name")).endswith(suffix))


def test_run_builds_messages_and_stops_on_exit() -> None:
    flow = _flow()
    run = _step(flow, ".run")
    changes = {(item["name"], item["op"]) for item in run["state_changes"]}
    assert ("self.messages", "=") in changes
    assert ("self.messages", "extend") in changes
    assert any(item["name"].endswith("add_messages") for item in run["calls"])
    assert any(item["kind"] == "break" or "exit" in item.get("text", "") for item in run["conditions"])
    assert run["evidence"]["path"].endswith("agents/default.py")
    assert run["evidence"]["line"] == run["line"]


def test_query_updates_cost_and_does_not_call_limits() -> None:
    flow = _flow()
    query = _step(flow, "DefaultAgent.query")
    names = {item["name"] for item in query["calls"]}
    assert "self.model.query" in names
    assert "LimitsExceeded" not in names
    assert "TimeExceeded" not in names
    raised = {item["name"]: item.get("bases") or [] for item in query.get("raises") or []}
    assert "InterruptAgentFlow" in raised.get("LimitsExceeded", [])
    changes = {item["name"] for item in query["state_changes"]}
    assert "self.n_calls" in changes
    assert "self.cost" in changes
    assert any(item["name"] == "self.messages" and item["how"] == "passed" for item in query["inputs"])
    assert any("cost_limit" in item["text"] or "step_limit" in item["text"] for item in query["conditions"])


def test_init_and_format_message_are_in_the_flow() -> None:
    flow = _flow()
    init = _step(flow, ".__init__")
    changes = {(item["name"], item["op"]) for item in init["state_changes"]}
    assert ("self.messages", "=") in changes
    assert ("self.cost", "=") in changes
    assert ("self.n_calls", "=") in changes
    assert ("self._start_time", "=") in changes
    assert _step(flow, "format_message")["path"].endswith("litellm_model.py")
    assert any(step["name"] == "expand_multimodal_content" for step in flow)
    query = _step(flow, "DefaultAgent.query")
    assert any("_start_time" in item["text"] for item in query["conditions"])


def test_actions_reach_environment_and_parser() -> None:
    flow = _flow()
    calls = [item["name"] for step in flow for item in step.get("calls") or []]
    assert "self.env.execute" in calls
    assert "self.model.format_observation_messages" in calls
    assert "parse_toolcall_actions" in calls
    assert not any(str(step.get("path", "")).endswith("programbench.yaml") for step in flow)
