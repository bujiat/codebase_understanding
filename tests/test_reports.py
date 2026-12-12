"""固定数据检查两份报告，不调用模型。"""

from codeintel.indexing.evolution_summary import build_evolution_document, format_evolution_report
from codeintel.indexing.project_summary import format_user_project_analysis

REPO = {"commit_id": "abc123def456", "branch": "main", "path": "/tmp/other-tool"}
MANIFEST = {
    "name": "other-tool",
    "description": "A data tool.",
    "readme_lead": "Reads tables.",
    "scripts": {"other": "other.main:main"},
}


def _understanding(graph, **checks):
    return format_user_project_analysis(REPO, MANIFEST, {}, graph, **checks)


def test_understanding_sections_and_unknowns():
    text = _understanding({"parts": [], "execution_flow": [], "architecture": {}})
    for heading in ("## 项目介绍", "## 系统架构", "## 核心机制", "## 设计分析"):
        assert heading in text
    assert "## 核心功能" not in text
    assert "## 使用与扩展" not in text
    assert "## 限制与风险" not in text
    assert "other.main:main" in text
    assert "Reads tables." not in text
    assert "A data tool." in text
    assert "未知" in text
    assert "极简" not in text
    assert "DefaultAgent" not in text
    assert "mini-swe-agent" not in text
    assert "任务交给代理" not in text


def test_understanding_prints_evidence_path():
    graph = {
        "parts": [{"name": "Loader", "type_name": "class", "text": "load rows"}],
        "execution_flow": [
            {
                "name": "Loader.load",
                "path": "pkg/load.py",
                "line": 10,
                "calls": [{"name": "Table.read"}],
                "inputs": [{"name": "path", "how": "arg"}],
                "outputs": [{"name": "rows"}],
                "state_changes": [],
                "conditions": [],
                "raises": [],
                "catches": [],
            }
        ],
        "architecture": {},
    }
    text = _understanding(graph)
    assert "pkg/load.py:10" in text
    assert "Loader.load" in text
    assert "输入 `path`" not in text


def test_diagram_links_only_a_unique_name():
    def step(name, calls):
        return {
            "name": name,
            "path": "pkg/app.py",
            "line": 1,
            "calls": [{"name": call} for call in calls],
            "inputs": [],
            "outputs": [],
            "state_changes": [],
            "conditions": [],
            "raises": [],
            "catches": [],
        }

    text = _understanding(
        {
            "parts": [],
            "execution_flow": [
                step("App.run", ["self.step", "self.env.execute"]),
                step("App.step", []),
                step("Docker.execute", []),
                step("Local.execute", []),
            ],
            "architecture": {},
        }
    )
    assert "Docker.execute" not in text
    assert "Local.execute" not in text
    assert "App.run" in text


def test_model_query_is_the_interface_not_a_same_named_function():
    def step(name, calls):
        return {
            "name": name,
            "path": "pkg/agent.py",
            "line": 1,
            "calls": [{"name": call} for call in calls],
            "inputs": [],
            "outputs": [],
            "state_changes": [],
            "conditions": [],
            "raises": [],
            "catches": [],
        }

    text = _understanding(
        {
            "parts": [],
            "architecture": {
                "bindings": [
                    {
                        "class": "DefaultAgent",
                        "path": "pkg/agent.py",
                        "line": 39,
                        "parameters": [
                            {"name": "model", "type": "Model"},
                            {"name": "env", "type": "Environment"},
                        ],
                    }
                ]
            },
            "model_fallback": {
                "class_name": "LitellmModel",
                "function": "get_model_class",
                "path": "pkg/models.py",
                "line": 113,
            },
            "execution_flow": [
                step("DefaultAgent.query", ["self.model.query"]),
                step("LitellmModel.query", []),
                step("DefaultAgent.execute_actions", ["self.env.execute"]),
                step("LocalEnvironment.execute", []),
            ],
        }
    )
    architecture = text.split("## 系统架构", 1)[1].split("##", 1)[0]
    assert "DefaultAgent" in architecture
    assert "Model" in architecture
    assert "Environment" in architecture
    assert "LitellmModel" in architecture
    assert "LocalEnvironment.execute" not in text
    assert "LitellmModel.query" not in text


def test_save_evidence_uses_the_write_not_the_call():
    text = _understanding(
        {
            "parts": [],
            "execution_flow": [
                {
                    "name": "Agent.run",
                    "path": "pkg/agent.py",
                    "line": 88,
                    "end": 124,
                    "calls": [{"name": "self.save", "line": 121}],
                    "inputs": [],
                    "outputs": [],
                    "state_changes": [],
                    "conditions": [],
                    "raises": [],
                    "catches": [],
                },
                {
                    "name": "Agent.save",
                    "path": "pkg/agent.py",
                    "line": 182,
                    "end": 190,
                    "calls": [
                        {"name": "self.serialize", "line": 186},
                        {"name": "path.write_text", "line": 189},
                    ],
                    "inputs": [],
                    "outputs": [],
                    "state_changes": [],
                    "conditions": [],
                    "raises": [],
                    "catches": [],
                },
            ],
            "architecture": {},
        },
        execution_check={
            "ok": True,
            "items": [
                {
                    "id": "保存轨迹",
                    "fact": "save 把轨迹写入 JSON 文件。",
                    "evidence": ["pkg/agent.py:121", "pkg/other.py:10"],
                    "unknown": "",
                }
            ],
        },
    )
    stage = text.split("## 核心机制", 1)[1].split("##", 1)[0]
    assert "pkg/agent.py:189" in stage
    assert "pkg/other.py:10" in stage
    assert "pkg/agent.py:121" not in stage


def test_private_helper_stays_a_location() -> None:
    text = _understanding(
        {
            "parts": [],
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
            ],
            "architecture": {},
        },
        execution_check={
            "ok": True,
            "items": [
                {
                    "id": "准备消息",
                    "fact": "清空消息列表",
                    "evidence": ["pkg/app.py:1"],
                    "unknown": "",
                },
                {
                    "id": "_run：子进程",
                    "fact": "Popen 然后超时杀掉整个进程组",
                    "evidence": ["pkg/local.py:72"],
                    "unknown": "",
                },
            ],
        },
    )
    assert "Popen 然后超时杀掉整个进程组" not in text
    assert "pkg/local.py:72" not in text


def test_motive_marks_author_or_unknown():
    stated = _understanding(
        {"parts": [], "execution_flow": [], "architecture": {}},
        motive_check={"ok": True, "text": "作者说明：配置里写了原因。\n结论：已说明"},
    )
    assert "作者明确说明" in stated
    missing = _understanding({"parts": [], "execution_flow": [], "architecture": {}})
    assert "动机：未知" in missing


def _evolution_graph():
    return {
        "evolution_window": {
            "commit_count": 2,
            "from_date": "2020-01-01",
            "to_date": "2020-02-01",
            "rule": "test",
            "commits": [],
        },
        "execution_flow": [],
        "event_analyses": [
            {
                "feature": "保存结果",
                "before_behavior": "不写文件",
                "limitation": "结果只留在内存",
                "after_behavior": "写入 out.txt",
                "mechanism": "open 之后 write",
                "impact": "调用方要处理磁盘错误",
                "lessons": "assert path.exists",
                "unknowns": ["设计动机", "调查不完整"],
                "incomplete": True,
                "parent": "aaaa1111bbbb",
                "still_in_head": False,
                "evidence": {"commit_id": "bbbbbbbbbbbbcccc", "path": "src/a.py", "symbol": "save"},
                "removed_lines": ["return data"],
                "added_lines": ["path.write_text(data)"],
            }
        ],
        "change_events": [
            {
                "commit_id": "bbbbbbbbbbbbcccc",
                "parent": "aaaa1111bbbb^",
                "files": [
                    {
                        "path": "src/a.py",
                        "role": "implementation",
                        "symbol": "save",
                        "flow_step": "",
                        "patch_excerpt": "-return data\n+path.write_text(data)\n",
                    },
                    {
                        "path": "src/b.py",
                        "role": "implementation",
                        "symbol": "load",
                        "flow_step": "",
                        "patch_excerpt": "-keep()\n+load()\n",
                    },
                    {"path": "tests/test_a.py", "role": "test", "symbol": "", "flow_step": ""},
                ],
            }
        ],
        "theme_rows": [],
    }


def test_evolution_sections_files_and_incomplete():
    graph = _evolution_graph()
    text = format_evolution_report(REPO, MANIFEST, graph)
    for heading in ("## 分析范围", "## 项目介绍", "## 演进概览", "## 重要变更事件", "## 分析限制"):
        assert heading in text
    assert "## 演进主题" not in text
    assert "A data tool" in text
    assert "Reads tables." not in text
    assert "bbbbbbbbbbbb" in text
    assert "src/a.py" in text
    assert "父版本：" not in text
    assert "删「keep()」" not in text
    assert "增「load()」" not in text
    assert "调查不完整" in text
    assert "不能把以上内容当成完整分析" in text
    assert "极简" not in text
    assert "任务交给代理" not in text
    assert "当前版本的执行步骤" not in text
    doc = build_evolution_document(REPO, graph)
    excerpts = [item.get("patch_excerpt") or "" for item in doc["change_events"][0]["files"]]
    assert any("return data" in excerpt for excerpt in excerpts)
    assert any("keep()" in excerpt for excerpt in excerpts)
    assert {item["path"] for item in doc["change_events"][0]["files"]} >= {"src/a.py", "src/b.py", "tests/test_a.py"}
    assert doc["evolution_window"]["commit_count"] == 2
    assert doc["event_analyses"][0]["feature"] == "保存结果"
    assert doc["event_analyses"][0]["parent"] == "aaaa1111bbbb"
    assert doc["event_analyses"][0]["removed_lines"] == ["return data"]
    assert "unknowns" in doc


def test_evolution_missing_evidence_is_unknown():
    text = format_evolution_report(
        REPO,
        MANIFEST,
        {"evolution_window": {}, "event_analyses": [], "change_events": [], "execution_flow": [], "deep_events": []},
    )
    assert "提交窗口：未知" in text
    assert "未知" in text
    assert "调查不完整" not in text


def test_complete_event_is_not_marked_incomplete():
    graph = _evolution_graph()
    item = graph["event_analyses"][0]
    item["incomplete"] = False
    item["unknowns"] = ["设计动机"]
    item["still_in_head"] = True
    text = format_evolution_report(REPO, MANIFEST, graph)
    assert "不能把以上内容当成完整分析" not in text
    assert "当前版本仍能看到这次新增的文字" not in text
    assert item["still_in_head"] is True
