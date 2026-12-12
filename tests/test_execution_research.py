import json
from functools import lru_cache
from pathlib import Path

import pytest

from codeintel.application.project_analysis import execution_evidence, explain_execution
from codeintel.indexing.entry_graph import build_entry_graph
from codeintel.indexing.project_summary import format_user_project_analysis, read_project_manifest

REPO = Path(r"D:\testProject\fullstack\github_repo\mini-swe-agent")


@lru_cache(maxsize=1)
def _graph():
    if not REPO.is_dir():
        pytest.skip(f"本地仓库不存在: {REPO}")
    return build_entry_graph(str(REPO), read_project_manifest(str(REPO)))


def _reply(stages: list[dict]) -> dict:
    return {"role": "assistant", "content": json.dumps({"stages": stages}, ensure_ascii=False)}


def _items() -> list[dict]:
    return [
        {
            "title": "准备并请求模型",
            "explanation": "清空消息列表后进入循环，达到 cost_limit 就停止。",
            "unknown": "",
            "evidence": ["src/minisweagent/agents/default.py:91"],
        }
    ]


@pytest.mark.integration
def test_evidence_contains_real_steps_and_source() -> None:
    text = execution_evidence(str(REPO), _graph())
    assert "DefaultAgent.run" in text
    assert "self.env.execute" in text
    assert "parse_toolcall_actions" in text
    assert "源码 src/minisweagent/agents/default.py:88" in text
    names = [step["name"] for step in _graph()["execution_flow"]]
    assert "DefaultAgent.save" in names
    assert "LocalEnvironment._check_finished" in names
    assert "programbench.yaml" not in text


@pytest.mark.integration
def test_explain_execution_keeps_grounded_json() -> None:
    seen = {}

    def complete(messages, tools):
        seen["task"] = messages[-1]["content"]
        seen["tools"] = [item["function"]["name"] for item in tools]
        return _reply(_items())

    result = explain_execution(str(REPO), _graph(), complete_fn=complete)
    assert result["ok"] is True
    assert result["items"][0]["id"] == "准备并请求模型"
    assert "清空消息列表" in result["items"][0]["fact"]
    assert "self.model.query" in seen["task"]
    assert seen["tools"] == ["read_file", "search_code"]


@pytest.mark.integration
def test_overlong_citation_is_clipped_to_lines_actually_read() -> None:
    items = _items()
    items[0]["evidence"] = ["src/minisweagent/agents/default.py:88-400"]

    result = explain_execution(str(REPO), _graph(), complete_fn=lambda messages, tools: _reply(items))
    assert result["ok"] is True
    evidence = result["items"][0]["evidence"][0]
    assert evidence.startswith("src/minisweagent/agents/default.py:88")
    assert not evidence.endswith("-400")
    assert result["items"][0]["fact"]
    assert "超出" not in result["items"][0]["unknown"]


@pytest.mark.integration
def test_explain_execution_drops_lines_outside_the_packet() -> None:
    items = _items()
    items[0]["explanation"] = "文件第一行有循环"
    items[0]["evidence"] = ["src/minisweagent/environments/local.py:1"]

    result = explain_execution(str(REPO), _graph(), complete_fn=lambda messages, tools: _reply(items))
    assert result["ok"] is True
    assert result["items"][0]["fact"] == ""
    assert "超出" in result["items"][0]["unknown"]


@pytest.mark.integration
def test_report_names_real_functions() -> None:
    graph = _graph()
    execution = {
        "ok": True,
        "items": [
            {
                "id": "准备消息",
                "fact": "清空消息列表",
                "inference": "",
                "unknown": "",
                "evidence": ["src/minisweagent/agents/default.py:91"],
            }
        ],
    }
    text = format_user_project_analysis(
        {"commit_id": "abc", "branch": "main", "path": str(REPO)},
        read_project_manifest(str(REPO)),
        {},
        graph,
        execution_check=execution,
    )
    assert "组消息" not in text
    assert "sequenceDiagram" not in text
    assert "DefaultAgent" in text
    assert "拼错配置" not in text
    assert "InterruptAgentFlow" not in text
    assert "n_calls" not in text


def test_short_citation_range_maps_to_the_real_file(tmp_path: Path) -> None:
    source = tmp_path / "pkg" / "app.py"
    source.parent.mkdir()
    source.write_text("def run():\n    return 1\n", encoding="utf-8")
    graph = {
        "execution_flow": [
            {
                "name": "App.run",
                "path": "pkg/app.py",
                "line": 1,
                "calls": [],
                "inputs": [],
                "outputs": [],
                "state_changes": [],
                "conditions": [],
                "raises": [],
                "catches": [],
            }
        ]
    }

    def complete(messages, tools):
        return _reply(
            [
                {
                    "title": "返回结果",
                    "explanation": "run 直接返回 1。",
                    "unknown": "",
                    "evidence": ["app.py:1-2"],
                }
            ]
        )

    result = explain_execution(str(tmp_path), graph, complete_fn=complete)
    assert result["ok"] is True
    assert result["items"][0]["evidence"] == ["pkg/app.py:1-2"]
    assert result["items"][0]["fact"] == "run 直接返回 1。"


def test_ambiguous_short_name_is_not_rewritten(tmp_path: Path) -> None:
    for folder in ("left", "right"):
        file = tmp_path / folder / "app.py"
        file.parent.mkdir()
        file.write_text("def run():\n    return 1\n", encoding="utf-8")
    graph = {
        "execution_flow": [
            {
                "name": "Left.run",
                "path": "left/app.py",
                "line": 1,
                "calls": [],
                "inputs": [],
                "outputs": [],
                "state_changes": [],
                "conditions": [],
                "raises": [],
                "catches": [],
            },
            {
                "name": "Right.run",
                "path": "right/app.py",
                "line": 1,
                "calls": [],
                "inputs": [],
                "outputs": [],
                "state_changes": [],
                "conditions": [],
                "raises": [],
                "catches": [],
            },
        ]
    }

    def complete(messages, tools):
        return _reply(
            [{"title": "返回", "explanation": "返回 1。", "unknown": "", "evidence": ["app.py:1"]}]
        )

    result = explain_execution(str(tmp_path), graph, complete_fn=complete)
    assert result["ok"] is False
    assert "对不上" in result["text"]


@pytest.mark.integration
def test_explain_execution_rejects_unknown_path() -> None:
    items = _items()
    items[0]["evidence"] = ["src/minisweagent/no_such.py:1"]

    result = explain_execution(str(REPO), _graph(), complete_fn=lambda messages, tools: _reply(items))
    assert result["ok"] is False
    assert "对不上" in result["text"]
