from pathlib import Path

import pytest

from codeintel.application.change_event import build_change_event, theme_candidates
from codeintel.application.project_evolution import window_commit_ids
from codeintel.indexing.entry_graph import build_entry_graph
from codeintel.indexing.project_summary import read_project_manifest

# 这些提交只属于这份 Mini 仓库的测试，不写进分析入口。
MINI_COMMITS = (
    "147121ff35ba95b6e405bdc846d855dff21c00d3",
    "40fa36522015a6bc6cf14411382b662b42083bf1",
    "28cbf374353b8e6f0014190dd131f3bbfd0dc85e",
)

REPO = Path(r"D:\testProject\fullstack\github_repo\mini-swe-agent")


def test_window_commits_come_from_the_repo_window() -> None:
    graph = {
        "evolution_window": {
            "commits": [
                {"commit_id": "abc123def456", "subject": "fix loader"},
                {"commit_id": "def456abc789", "subject": "bump version 1.2.3"},
            ]
        },
        "chore_commit_ids": [],
    }
    assert window_commit_ids(graph) == ["abc123def456"]
    assert window_commit_ids(graph, "9999aaaa") == ["abc123def456", "9999aaaa"]
    assert "40fa36522015" not in window_commit_ids(graph)


def test_same_step_alone_is_not_a_theme() -> None:
    events = [
        {"commit_id": "aaaa", "system_slice": {"touched_steps": ["解析模型输出"]}, "files": []},
        {"commit_id": "bbbb", "system_slice": {"touched_steps": ["解析模型输出"]}, "files": []},
        {"commit_id": "cccc", "system_slice": {"touched_steps": ["评测配置"]}, "files": []},
    ]
    found = theme_candidates(events)
    assert found == []


def test_cross_identifier_confirms_theme() -> None:
    events = [
        {
            "commit_id": "aaaa1111",
            "system_slice": {"touched_steps": ["Model.parse"]},
            "files": [{"patch_excerpt": "+raise FormatError", "flow_detail": "抛出 FormatError"}],
        },
        {
            "commit_id": "bbbb2222",
            "system_slice": {"touched_steps": ["Agent.run"]},
            "files": [{"patch_excerpt": "+self.cost += 1", "flow_detail": "捕获 FormatError"}],
        },
    ]
    found = theme_candidates(events)
    assert found[0]["confirmed"] is False
    assert "FormatError" in found[0]["evidence"]


@pytest.mark.integration
def test_phase1_analysis_uses_flow_and_diff() -> None:
    if not REPO.is_dir():
        pytest.skip(f"本地仓库不存在: {REPO}")
    from codeintel.application.event_analysis import analyze_change_events

    graph = build_entry_graph(str(REPO), read_project_manifest(str(REPO)))
    flow = graph.get("execution_flow") or []
    events = [build_change_event(str(REPO), commit, flow, graph) for commit in MINI_COMMITS]
    analyses = analyze_change_events(events)
    assert len(analyses) == 3
    cost = next(item for item in analyses if item["commit_id"].startswith("40fa36522015"))
    assert "agents/default.py" in cost["mechanism"]
    assert "花费上限若只看" not in cost["mechanism"]
    assert "has_tool_calls 为 false" not in cost["after_behavior"]
    assert len(cost["evidence"]["files"]) >= 2
    assert cost["evidence"]["path"].endswith("agents/default.py")
    assert "设计动机" in cost["unknowns"]
    assert "claims" not in events[0]
    prompt_event = next(item for item in events if str(item["commit_id"]).startswith("28cbf374353b"))
    assert any(item["path"].endswith("programbench.yaml") for item in prompt_event["files"])
    prompt = next(item for item in analyses if str(item["commit_id"]).startswith("28cbf374353b"))
    assert "programbench.yaml" in prompt["mechanism"]
    tool = next(item for item in analyses if str(item["commit_id"]).startswith("147121ff35ba"))
    assert tool["evidence"]["symbol"] == "parse_toolcall_actions" or "parse_toolcall_actions" in tool["mechanism"]


@pytest.mark.integration
def test_phase1_three_events_keep_facts() -> None:
    if not REPO.is_dir():
        pytest.skip(f"本地仓库不存在: {REPO}")
    graph = build_entry_graph(str(REPO), read_project_manifest(str(REPO)))
    flow = graph.get("execution_flow") or []
    events = [build_change_event(str(REPO), commit, flow, graph) for commit in MINI_COMMITS]
    assert len(events) == 3
    by_prefix = {event["commit_id"][:12]: event for event in events}
    cost = by_prefix["40fa36522015"]
    paths = {item["path"] for item in cost["files"]}
    assert any(path.endswith("agents/default.py") for path in paths)
    assert cost["tests"]
    agent = next(item for item in cost["files"] if item["path"].endswith("agents/default.py"))
    assert agent["mapping_grain"] == "symbol"
    assert agent["flow_step"] == "DefaultAgent.run"
    assert agent["patch_excerpt"]
    prompt = by_prefix["28cbf374353b"]
    assert prompt["config"]
    yaml = next(item for item in prompt["files"] if item["path"].endswith("programbench.yaml"))
    assert yaml["role"] == "config"
    assert yaml["flow_step"] == ""
    toolcall = by_prefix["147121ff35ba"]
    parsed = next(item for item in toolcall["files"] if item["path"].endswith("actions_toolcall.py"))
    assert parsed["flow_step"] == "parse_toolcall_actions"
    assert "claims" not in cost


def test_theme_stays_candidate_until_model_cites_evidence() -> None:
    from codeintel.application.event_investigate import judge_themes

    events = [
        {
            "commit_id": "aaaa11112222",
            "system_slice": {"touched_steps": ["Model.parse"]},
            "files": [{"patch_excerpt": "+raise FormatError", "flow_detail": "抛出 FormatError"}],
        },
        {
            "commit_id": "bbbb22223333",
            "system_slice": {"touched_steps": ["Agent.run"]},
            "files": [{"patch_excerpt": "+self.cost += 1", "flow_detail": "捕获 FormatError"}],
        },
    ]

    def refuse(messages, tools):
        assert tools
        assert "read_file" not in {item["function"]["name"] for item in tools}
        return {"role": "assistant", "content": '{"decisions":[{"commits":["aaaa11112222","bbbb22223333"],"confirmed":true,"because":"只是同一步骤"}]}'}

    refused = judge_themes(".", events, complete_fn=refuse)
    assert refused[0]["confirmed"] is False

    def accept(messages, tools):
        return {
            "role": "assistant",
            "content": '{"decisions":[{"commits":["aaaa11112222","bbbb22223333"],"confirmed":true,"because":"两边都碰到 FormatError"}]}',
        }

    accepted = judge_themes(".", events, complete_fn=accept)
    assert accepted[0]["confirmed"] is True
    assert "FormatError" in accepted[0]["reason"]


def test_model_lessons_keep_asserts() -> None:
    from codeintel.application.event_investigate import investigate_events

    event = {"commit_id": "40fa36522015", "parent": "40fa36522015^", "files": [{"path": "a.py", "patch_excerpt": "+x"}]}
    analysis = {
        "step": "DefaultAgent.run",
        "mechanism": "原句",
        "lessons": "测试新增的检查：assert info['exit_status'] == 'LimitsExceeded'",
        "unknowns": ["设计动机"],
        "evidence": {"path": "a.py", "symbol": "run", "grain": "symbol", "uncertainty": "low"},
    }

    def answer(messages, tools):
        return {
            "role": "assistant",
            "content": '{"feature":"费用","before_behavior":"改前","limitation":"漏记","after_behavior":"补记","mechanism":"补上 cost","impact":"上限会看到","lessons":"应该记账","unknowns":["设计动机"]}',
        }

    found = investigate_events(".", [event], [analysis], complete_fn=answer)
    assert "assert" in found[0]["lessons"]
    assert found[0]["investigation"]["kept"] is False
    assert found[0].get("after_behavior") != "补记"


def test_model_paragraph_is_not_cut_mid_sentence() -> None:
    from codeintel.application.event_investigate import _clip

    text = "父版本在解析失败时不累加花费。" * 40
    assert _clip(text) == text


def test_incomplete_investigation_keeps_facts() -> None:
    from codeintel.application.event_investigate import investigate_events

    event = {"commit_id": "40fa36522015", "parent": "40fa36522015^", "files": [{"path": "a.py", "patch_excerpt": "+x"}]}
    analysis = {
        "commit_id": "40fa36522015",
        "step": "DefaultAgent.run",
        "mechanism": "原句",
        "unknowns": ["设计动机"],
        "evidence": {"path": "a.py", "symbol": "run", "grain": "symbol", "uncertainty": "low"},
    }

    def empty(messages, tools):
        return {"role": "assistant", "content": "没有 JSON"}

    found = investigate_events(".", [event], [analysis], complete_fn=empty)
    assert found[0]["mechanism"] == "原句"
    assert "调查不完整" in found[0]["unknowns"]
    assert found[0]["evidence"]["path"] == "a.py"
