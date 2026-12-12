import json
import os
import subprocess
from pathlib import Path

from codeintel.application.change_event import build_change_event, theme_candidates
from codeintel.application.event_analysis import analyze_change_event, mark_still_present
from codeintel.application.event_investigate import _event_task, investigate_events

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
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=_ENV,
    )
    return result.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _history(tmp_path: Path) -> dict[str, str]:
    repo = tmp_path / "sample"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    _git(repo, "init", "-b", "main")
    gap = "\n".join(f"    value += {index}" for index in range(30))
    (repo / "src" / "app.py").write_text(
        f"def alpha():\n    return 1\n\n\ndef middle():\n    value = 0\n{gap}\n    return value\n\n\ndef beta():\n    return 2\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_app.py").write_text("def test_alpha():\n    assert alpha() == 1\n", encoding="utf-8")
    added = _commit(repo, "add python module and test")
    edited_text = (repo / "src" / "app.py").read_text(encoding="utf-8").replace("return 1", "return 3", 1).replace("return 2", "return 4", 1)
    (repo / "src" / "app.py").write_text(edited_text, encoding="utf-8")
    edited = _commit(repo, "edit two functions")
    (repo / "main.go").write_text("package main\n\nfunc Work() int {\n    return 1\n}\n", encoding="utf-8")
    golang = _commit(repo, "add go file")
    (repo / "config").mkdir()
    (repo / "config" / "settings.yaml").write_text("name: demo\n", encoding="utf-8")
    config = _commit(repo, "add settings")
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    document = _commit(repo, "add guide")
    (repo / "misc").mkdir()
    (repo / "misc" / "payload.xyz").write_text("opaque payload\n", encoding="utf-8")
    unknown = _commit(repo, "add unknown file")
    (repo / "assets").mkdir()
    (repo / "assets" / "picture.bin").write_bytes(b"\0\1\2\3")
    binary = _commit(repo, "add binary")
    (repo / "extra.py").write_text("def extra():\n    return 0\n", encoding="utf-8")
    _commit(repo, "add extra")
    _git(repo, "mv", "extra.py", "moved.py")
    renamed = _commit(repo, "rename extra")
    _git(repo, "rm", "moved.py")
    deleted = _commit(repo, "delete moved")
    text = (repo / "src" / "app.py").read_text(encoding="utf-8").replace("return 3", "return 9")
    (repo / "src" / "app.py").write_text(text, encoding="utf-8")
    _commit(repo, "change alpha again")
    return {
        "repo": str(repo),
        "added": added,
        "edited": edited,
        "golang": golang,
        "config": config,
        "document": document,
        "unknown": unknown,
        "binary": binary,
        "renamed": renamed,
        "deleted": deleted,
        "head": _git(repo, "rev-parse", "HEAD"),
    }


def _read_commit(commit: str, call_id: str, path: str = "src/app.py") -> dict:
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": "read_file_at_commit",
                    "arguments": json.dumps({"commit": commit, "file_path": path, "start_line": 1, "max_lines": 40}),
                },
            }
        ],
    }


def _model_json(mechanism: str = "alpha 和 beta 的返回值一起改了") -> dict:
    return {
        "role": "assistant",
        "content": json.dumps(
            {
                "feature": "两个函数的返回值",
                "before_behavior": "父版本返回 1 和 2",
                "limitation": "未知",
                "after_behavior": "该提交返回 3 和 4",
                "mechanism": mechanism,
                "impact": "未知",
                "lessons": "应该记账",
                "current_state": "未知",
                "unknowns": ["设计动机"],
            },
            ensure_ascii=False,
        ),
    }


def _event(repo: str, commit: str) -> dict:
    return build_change_event(repo, commit, [])


def _file(event: dict, suffix: str) -> dict:
    return next(item for item in event["files"] if item["path"].endswith(suffix))


def test_one_commit_keeps_every_file_and_its_status(tmp_path: Path) -> None:
    made = _history(tmp_path)
    added = _event(made["repo"], made["added"])
    edited = _event(made["repo"], made["edited"])
    assert len(edited["parent"]) == 40
    assert edited["parent"] == made["added"]
    assert added["subject"]
    assert added["committed_at"]
    paths = {item["path"] for item in added["files"]}
    assert paths == {"src/app.py", "tests/test_app.py"}
    assert added["tests"] == ["tests/test_app.py"]
    assert _file(added, "src/app.py")["role"] == "implementation"
    assert _file(added, "test_app.py")["role"] == "test"

    source = _file(edited, "src/app.py")
    assert source["hunk_count"] >= 2
    assert len(source["changed_ranges"]) >= 2
    assert {"alpha", "beta"} <= set(source["symbols"])
    assert source["patch_truncated"] is False

    golang = _file(_event(made["repo"], made["golang"]), "main.go")
    assert golang["language"] == "go"
    assert golang["symbol"] == ""
    assert golang["historical_structure"] == "no_symbol_index"
    assert golang["role"] == "implementation"

    assert _file(_event(made["repo"], made["config"]), "settings.yaml")["role"] == "config"
    assert _file(_event(made["repo"], made["document"]), "guide.md")["role"] == "doc"
    unknown = _event(made["repo"], made["unknown"])
    assert _file(unknown, "payload.xyz")["role"] == "unrecognized"
    assert unknown["unrecognized"] == ["misc/payload.xyz"]
    assert _file(_event(made["repo"], made["binary"]), "picture.bin")["role"] == "binary"

    renamed = _file(_event(made["repo"], made["renamed"]), "moved.py")
    assert renamed["status"] == "renamed"
    assert renamed["old_path"] == "extra.py"
    deleted = _file(_event(made["repo"], made["deleted"]), "moved.py")
    assert deleted["status"] == "deleted"


def test_head_comparison_does_not_treat_leftover_text_as_the_same_behavior(tmp_path: Path) -> None:
    made = _history(tmp_path)
    event = _event(made["repo"], made["edited"])
    analysis = analyze_change_event(event)
    mark_still_present(made["repo"], made["head"], [analysis])
    assert analysis["head_relation"] == "changed"
    assert analysis["still_in_head"] is False

    current = analyze_change_event(_event(made["repo"], made["head"]))
    mark_still_present(made["repo"], made["head"], [current])
    assert current["head_relation"] == "same"
    assert current["still_in_head"] is True


def test_unrelated_events_stay_apart_and_shared_symbols_stay_unconfirmed() -> None:
    apart = [
        {"commit_id": "aaaa11112222", "files": [{"symbol": "Alpha", "patch_excerpt": "+def Alpha():"}], "system_slice": {"touched_steps": ["same"]}},
        {"commit_id": "bbbb22223333", "files": [{"symbol": "Beta", "patch_excerpt": "+def Beta():"}], "system_slice": {"touched_steps": ["same"]}},
    ]
    assert theme_candidates(apart) == []
    linked = [
        {"commit_id": "aaaa11112222", "files": [{"symbol": "Work", "patch_excerpt": "+def Work():"}]},
        {"commit_id": "bbbb22223333", "files": [{"symbol": "Work", "patch_excerpt": "Work"}]},
    ]
    found = theme_candidates(linked)
    assert found[0]["confirmed"] is False
    assert "Work" in found[0]["evidence"]


def test_model_failure_keeps_rule_facts_and_records_the_tool_call(tmp_path: Path) -> None:
    made = _history(tmp_path)
    event = _event(made["repo"], made["edited"])
    analysis = analyze_change_event(event)
    added_task = _event_task(_event(made["repo"], made["added"]), analysis, {})
    assert {item["path"] for item in added_task["files"]} == {"src/app.py", "tests/test_app.py"}
    seen = {}

    def call_then_answer(messages, tools):
        tool_count = sum(1 for item in messages if item.get("role") == "tool")
        if tools and tool_count == 0:
            task = next(item["content"] for item in messages if "<task>" in item.get("content", ""))
            seen["task"] = task
            return _read_commit(event["parent"], "read-parent")
        if tools and tool_count == 1:
            return _read_commit(event["commit_id"], "read-target")
        return {
            "role": "assistant",
            "content": json.dumps(
                {
                    "feature": "两个函数的返回值",
                    "before_behavior": "父版本返回 1 和 2",
                    "limitation": "未知",
                    "after_behavior": "该提交返回 3 和 4",
                    "mechanism": "alpha 和 beta 的返回值一起改了",
                    "impact": "未知",
                    "lessons": "没有相关测试",
                    "current_state": "未知",
                    "unknowns": ["设计动机"],
                },
                ensure_ascii=False,
            ),
        }

    found = investigate_events(made["repo"], [event], [analysis], complete_fn=call_then_answer)
    assert "src/app.py" in seen["task"]
    assert event["parent"] in seen["task"]
    assert found[0]["investigation"]["kept"] is True
    assert found[0]["investigation"]["tools"][0]["name"] == "read_file_at_commit"
    assert found[0]["investigation"]["tools"][0]["arguments"]["commit"] == event["parent"]
    assert found[0]["source"] == "model"

    def broken(messages, tools):
        return {"role": "assistant", "content": '{"feature": 1}'}

    failed = investigate_events(made["repo"], [event], [analysis], complete_fn=broken)
    assert failed[0]["incomplete"] is True
    assert "调查不完整" in failed[0]["unknowns"]
    assert "src/app.py" in failed[0]["mechanism"]
    assert failed[0]["investigation"]["kept"] is False

    def outside(messages, tools):
        tool_count = sum(1 for item in messages if item.get("role") == "tool")
        if tools and tool_count == 0:
            return _read_commit(event["parent"], "out-parent")
        if tools and tool_count == 1:
            return _read_commit(event["commit_id"], "out-target")
        return {
            "role": "assistant",
            "content": json.dumps(
                {
                    "feature": "返回值",
                    "before_behavior": "未知",
                    "limitation": "未知",
                    "after_behavior": "未知",
                    "mechanism": "同时改了 missing.go",
                    "impact": "未知",
                    "lessons": "未知",
                    "current_state": "未知",
                    "unknowns": ["设计动机"],
                },
                ensure_ascii=False,
            ),
        }

    leaked = investigate_events(made["repo"], [event], [analysis], complete_fn=outside)
    assert "模型提到了本次提交之外的路径" in leaked[0]["unknowns"]


def test_model_and_tool_failures_keep_rule_facts(tmp_path: Path) -> None:
    from codeintel.agent.research import ModelError

    made = _history(tmp_path)
    event = _event(made["repo"], made["edited"])
    analysis = analyze_change_event(event)

    def request_fails(messages, tools):
        raise ModelError("HTTP 503")

    failed = investigate_events(made["repo"], [event], [analysis], complete_fn=request_fails)
    assert failed[0]["incomplete"] is True
    assert "src/app.py" in failed[0]["mechanism"]
    assert failed[0]["investigation"]["kept"] is False

    def tool_then_answer(messages, tools):
        if tools and not any(item.get("role") == "tool" for item in messages):
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "bad-1",
                        "type": "function",
                        "function": {
                            "name": "read_file_at_commit",
                            "arguments": json.dumps({"commit": event["commit_id"], "file_path": "missing.py"}),
                        },
                    }
                ],
            }
        return {
            "role": "assistant",
            "content": json.dumps(
                {
                    "feature": "返回值",
                    "before_behavior": "未知",
                    "limitation": "未知",
                    "after_behavior": "未知",
                    "mechanism": "只根据已读到的 diff",
                    "impact": "未知",
                    "lessons": "未知",
                    "current_state": "未知",
                    "unknowns": ["设计动机"],
                },
                ensure_ascii=False,
            ),
        }

    recovered = investigate_events(made["repo"], [event], [analysis], complete_fn=tool_then_answer)
    assert recovered[0]["investigation"]["kept"] is False
    assert recovered[0]["incomplete"] is True
    assert recovered[0].get("source") != "model"
    assert recovered[0]["investigation"]["tools"][0]["status"] == "error"
    assert "src/app.py" in recovered[0]["mechanism"]
    assert "只根据已读到的 diff" not in recovered[0]["mechanism"]


def test_foreign_repository_enters_evolution_without_a_python_entry(tmp_path: Path) -> None:
    made = _history(tmp_path)
    from codeintel.application.project_evolution import run_project_evolution
    from codeintel.repository.git_client import get_repository_info

    result = run_project_evolution(made["repo"], get_repository_info(made["repo"]), use_llm=False)
    text = result["markdown"]
    assert "## 重要变更事件" in text
    assert "## 分析限制" in text
    assert "当前版本的执行步骤" not in text
    paths = {
        item["path"]
        for event in result["document"]["change_events"]
        for item in event["files"]
    }
    assert "main.go" in paths
    assert any(path.endswith("payload.xyz") for path in paths)
    languages = {
        item.get("language")
        for event in result["document"]["change_events"]
        for item in event["files"]
        if item["path"] == "main.go"
    }
    assert languages == {"go"}


def _scripted(steps: list):
    cursor = {"n": 0}

    def answer(messages, tools):
        step = steps[min(cursor["n"], len(steps) - 1)]
        cursor["n"] += 1
        return step

    return answer


def test_history_reads_gate_model_conclusions(tmp_path: Path) -> None:
    made = _history(tmp_path)
    event = _event(made["repo"], made["edited"])
    analysis = analyze_change_event(event)
    analysis["lessons"] = "测试新增的检查：assert kept == True"
    rule = analysis["mechanism"]

    both = investigate_events(
        made["repo"],
        [event],
        [analysis],
        complete_fn=_scripted(
            [
                _read_commit(event["parent"], "parent"),
                _read_commit(event["commit_id"], "target"),
                _model_json(),
            ]
        ),
    )
    assert both[0]["investigation"]["kept"] is True
    assert both[0]["incomplete"] is False
    assert both[0]["source"] == "model"
    assert "assert" in both[0]["lessons"]
    assert both[0]["after_behavior"] == "该提交返回 3 和 4"

    only_target = investigate_events(
        made["repo"],
        [event],
        [analysis],
        complete_fn=_scripted([_read_commit(event["commit_id"], "target"), _model_json("只看了目标")]),
    )
    assert only_target[0]["investigation"]["kept"] is False
    assert "父提交源码" in only_target[0]["investigation"]["reason"]
    assert only_target[0]["mechanism"] == rule

    only_parent = investigate_events(
        made["repo"],
        [event],
        [analysis],
        complete_fn=_scripted([_read_commit(event["parent"], "parent"), _model_json("只看了父版本")]),
    )
    assert only_parent[0]["investigation"]["kept"] is False
    assert "目标提交源码" in only_parent[0]["investigation"]["reason"]
    assert only_parent[0]["mechanism"] == rule

    failed_tool = investigate_events(
        made["repo"],
        [event],
        [analysis],
        complete_fn=_scripted(
            [
                _read_commit(event["parent"], "bad", path="missing.py"),
                _model_json("工具失败后编的"),
            ]
        ),
    )
    assert failed_tool[0]["investigation"]["kept"] is False
    assert failed_tool[0]["investigation"]["tools"][0]["status"] == "error"
    assert failed_tool[0]["mechanism"] == rule

    wrong = investigate_events(
        made["repo"],
        [event],
        [analysis],
        complete_fn=_scripted(
            [
                _read_commit(made["head"], "wrong-parent"),
                _read_commit(made["head"], "wrong-target"),
                _model_json("读错提交"),
            ]
        ),
    )
    assert wrong[0]["investigation"]["kept"] is False
    assert "缺少" in wrong[0]["investigation"]["reason"]
    assert wrong[0]["mechanism"] == rule

    invented = investigate_events(made["repo"], [event], [analysis], complete_fn=_scripted([_model_json("没有读代码")]))
    assert invented[0]["investigation"]["kept"] is False
    assert invented[0]["incomplete"] is True
    assert "父提交源码" in invented[0]["investigation"]["reason"]
    assert "目标提交源码" in invented[0]["investigation"]["reason"]
    assert invented[0]["mechanism"] == rule

    patch_only = {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "patch",
                "type": "function",
                "function": {
                    "name": "commit_patch",
                    "arguments": json.dumps({"commit": event["commit_id"], "file_path": "src/app.py"}),
                },
            }
        ],
    }
    diff_only = investigate_events(
        made["repo"],
        [event],
        [analysis],
        complete_fn=_scripted([patch_only, _model_json("只看了 diff")]),
    )
    assert diff_only[0]["investigation"]["kept"] is False
    assert "父提交源码" in diff_only[0]["investigation"]["reason"]

    root_event = _event(made["repo"], made["added"])
    root_analysis = analyze_change_event(root_event)
    root_rule = root_analysis["mechanism"]
    root = investigate_events(
        made["repo"],
        [root_event],
        [root_analysis],
        complete_fn=_scripted([_read_commit(root_event["commit_id"], "root"), _model_json("根提交也被说成前后对比")]),
    )
    assert root_event["parent"] == ""
    assert root[0]["investigation"]["kept"] is False
    assert "父提交源码" not in root[0]["investigation"]["reason"]
    assert "根提交没有父版本" in root[0]["investigation"]["reason"]
    assert root[0]["mechanism"] == root_rule
    assert root[0].get("source") != "model"
