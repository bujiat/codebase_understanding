import re
import tomllib
from collections import Counter
from pathlib import Path

from codeintel.indexing.file_indexer import SKIP_DIRS, SKIP_FILES, detect_languages, list_source_files
from codeintel.indexing.symbol_indexer import index_python_symbols

ENTRY_NAMES = ("cli.py", "__main__.py", "main.py", "app.py")


def _locale(manifest: dict) -> str:
    """用户报告统一用中文概括（英文仓库也翻成中文说明）。"""
    return "zh"


def _brief_model(text: str, locale: str = "zh", *, max_lines: int = 3) -> list[str]:
    """报告里只保留模型结论的短段；证据细节留在 JSON。"""
    if not text or not text.strip():
        return []
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    verdict = next((line for line in reversed(lines) if line.startswith("结论：")), "")
    head: list[str] = []
    for line in lines:
        if line.startswith("结论："):
            break
        if line in {"README.md", "作者说明"}:
            continue
        line = line.replace("（作者说明）", "").replace("(作者说明)", "").strip()
        if not line:
            continue
        if re.fullmatch(r"[\w./\\-]+:\d+(-\d+)?", line):
            continue
        if len(line) > 180:
            line = line[:177] + "..."
        head.append(line)
        if len(head) >= max_lines:
            break
    if head and verdict not in {"结论：已对比", "结论：已说明", "结论：对得上", "结论：作者说明"}:
        head = [head[0]]
    return head[:max_lines]


def _cn_role(text: str) -> str:
    mapping = {
        "Protocol for language models.": "语言模型接口",
        "Protocol for execution environments.": "执行环境接口",
        "Protocol for agents.": "代理接口",
    }
    t = (text or "").strip()
    return mapping.get(t, t[:80] if t else "未知")


def analyze_project_structure(repo_path: str) -> dict:
    """收集供 Agent / 剧本使用的结构索引（不直接面向终端用户）。"""
    languages = detect_languages(repo_path)
    files = list_source_files(repo_path)
    file_count = sum(item["file_count"] for item in languages["languages"])

    top_level: dict[str, int] = {}
    for item in files:
        parts = item["path"].split("/")
        root = parts[0] if len(parts) > 1 else "."
        top_level[root] = top_level.get(root, 0) + 1

    entry_candidates: set[str] = set()
    for item in files:
        path = item["path"]
        name = path.rsplit("/", 1)[-1]
        if name in ENTRY_NAMES or name == "pyproject.toml":
            entry_candidates.add(path)

    packages = sorted(
        item["path"].removesuffix("/__init__.py")
        for item in files
        if item["path"].endswith("__init__.py")
    )

    python_file_count = sum(1 for item in files if item["path"].endswith(".py"))
    summary: dict = {
        "primary_language": languages["primary_language"],
        "languages": languages["languages"],
        "file_count": file_count,
        "python_file_count": python_file_count,
        "ignore_rules": sorted(SKIP_DIRS),
        "top_level_dirs": sorted(top_level.items(), key=lambda row: (-row[1], row[0])),
        "entry_candidates": sorted(entry_candidates),
        "python_packages": packages,
    }

    if python_file_count == 0:
        summary["index_coverage"] = None
        return summary

    symbols = index_python_symbols(repo_path)
    classes = [row for row in symbols["symbols"] if row["kind"] == "class"]
    functions = [row for row in symbols["symbols"] if row["kind"] == "function"]

    prefix_counts: Counter[str] = Counter()
    for row in classes:
        parts = row["path"].split("/")
        prefix = "/".join(parts[:2]) if len(parts) >= 2 else parts[0]
        prefix_counts[prefix] += 1

    parse_errors = len(symbols["errors"])
    indexed = python_file_count - parse_errors
    summary["class_count"] = len(classes)
    summary["function_count"] = len(functions)
    summary["symbols_by_prefix"] = prefix_counts.most_common(10)
    summary["sample_classes"] = classes[:10]
    summary["sample_functions"] = functions[:10]
    summary["parse_errors"] = parse_errors
    summary["indexed_python_files"] = indexed
    summary["index_coverage"] = round(indexed / python_file_count, 4) if python_file_count else None
    return summary


def read_project_manifest(repo_path: str) -> dict:
    """从 pyproject / README 提取用户关心的项目说明（事实摘录）。"""
    root = Path(repo_path)
    manifest: dict = {"readme_lead": _read_readme_lead(root)}

    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return manifest

    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data.get("project", {})
    manifest["name"] = project.get("name")
    manifest["description"] = project.get("description")
    manifest["requires_python"] = project.get("requires-python")
    manifest["dependencies"] = list(project.get("dependencies") or [])
    manifest["scripts"] = dict(project.get("scripts") or {})
    manifest["urls"] = dict(project.get("urls") or {})
    where = (
        data.get("tool", {})
        .get("setuptools", {})
        .get("packages", {})
        .get("find", {})
        .get("where")
        or ["src", "."]
    )
    manifest["package_roots"] = [where] if isinstance(where, str) else list(where)
    return manifest


def format_structure_report(repo_info: dict, structure: dict) -> str:
    """结构盘点：只列索引事实。不解释项目职责或架构。"""
    lines = [
        "# 结构盘点",
        "",
        "这是文件、语言和符号的事实清单，用来核对索引。它不解释项目职责、架构或设计。",
        "",
        "## 仓库版本",
        f"- 路径：`{repo_info['path']}`",
        f"- 提交：`{repo_info['commit_id']}`（`{repo_info['branch']}`）",
        "",
        "## 文件与语言",
        f"- 文件总数：{structure['file_count']}",
        f"- 主语言：{structure['primary_language']}",
    ]
    for item in structure["languages"]:
        lines.append(f"- {item['language']}：{item['file_count']} 个文件")

    lines.extend(["", "## 忽略规则", "遍历时不进入以下目录："])
    for name in structure["ignore_rules"]:
        lines.append(f"- `{name}`")

    lines.extend(["", "## 顶层分布"])
    for name, count in structure["top_level_dirs"]:
        lines.append(f"- `{name}`：{count} 个文件")

    lines.extend(["", "## 主要源码目录", "下面是带 `__init__.py` 的 Python 包。"])
    packages = structure["python_packages"]
    if packages:
        for path in packages[:30]:
            lines.append(f"- `{path}`")
        if len(packages) > 30:
            lines.append(f"- 另有 {len(packages) - 30} 个包")
    else:
        lines.append("- 未发现 Python 包")

    lines.extend(["", "## 入口候选", "规则：文件名是 `cli.py`、`__main__.py`、`main.py`、`app.py` 或 `pyproject.toml`。"])
    if structure["entry_candidates"]:
        for path in structure["entry_candidates"]:
            lines.append(f"- `{path}`")
    else:
        lines.append("- 未发现")

    lines.extend(["", "## Python 符号"])
    if structure.get("index_coverage") is None:
        lines.append("- 没有 Python 文件，未做符号索引。")
    else:
        lines.append(f"- Python 文件：{structure['python_file_count']}")
        lines.append(f"- 解析成功：{structure['indexed_python_files']}")
        lines.append(f"- 解析失败：{structure['parse_errors']}")
        lines.append(f"- 索引覆盖率：{structure['index_coverage']}")
        lines.append(f"- 类：{structure['class_count']}")
        lines.append(f"- 函数：{structure['function_count']}")
        lines.extend(["", "代表性的类："])
        for row in structure["sample_classes"]:
            lines.append(f"- `{row['name']}` `{row['path']}:{row['line']}`")
        lines.extend(["", "代表性的函数："])
        for row in structure["sample_functions"]:
            lines.append(f"- `{row['name']}` `{row['path']}:{row['line']}`")
    return "\n".join(lines) + "\n"


def build_project_context(repo_info: dict, structure: dict) -> dict:
    """机器可读索引：目录、符号统计等，供后续 LangGraph 使用。"""
    return {
        "repository": repo_info,
        "structure_index": structure,
    }


def _read_readme_lead(root: Path) -> str:
    readme = root / "README.md"
    if not readme.is_file():
        return ""

    lines = readme.read_text(encoding="utf-8", errors="replace").splitlines()
    title = ""
    body: list[str] = []
    for line in lines:
        if line.startswith("<"):
            continue
        if line.startswith("# ") and not title:
            title = line.removeprefix("# ").strip()
            continue
        if not title:
            continue
        if not line.strip():
            if body:
                break
            continue
        if line.startswith("#"):
            if body:
                break
            continue
        if line.startswith(">") or line.startswith("`"):
            continue
        if "📣" in line or "](http" in line or "<br" in line.lower():
            continue
        body.append(line.strip())
        if len(body) >= 3:
            break

    if not title:
        return ""
    text = f"{title}. " + " ".join(body)
    return text[:900]


def _adopted(text: str) -> bool:
    """没采用或标成未知的模型回复，不写进报告。"""
    body = (text or "").strip()
    return bool(body) and "没有采用" not in body and not body.endswith("结论：未知")


def _model_block(label: str, text: str, locale: str = "zh", *, section: str | None = None) -> list[str]:
    rows = [f"### {label}"]
    limit = 16 if section == "compare" else 16 if section == "needs" else 6 if section == "motive" else 3
    brief = _brief_model(text, locale, max_lines=limit)
    for line in brief:
        if line.startswith("结论："):
            continue
        rows.append(f"- {line.lstrip('- ').strip()}")
    return rows


def _model_fallback_line(graph: dict, locale: str) -> str:
    fallback = graph.get("model_fallback") or {}
    if not fallback:
        return "- Model class when unset: unknown." if locale == "en" else "- 未指定模型类时：未知。"
    if locale == "en":
        return (
            f"- Default model class: `{fallback['class_name']}` via `{fallback['function']}` "
            f"(`{fallback['path']}:{fallback['line']}`)."
        )
    return (
        f"- 未指定模型类时默认 `{fallback['class_name']}`（`{fallback['function']}`，"
        f"`{fallback['path']}:{fallback['line']}`）。"
    )


def _step_named(graph: dict, suffix: str) -> dict | None:
    for step in graph.get("execution_flow") or []:
        if isinstance(step, dict) and str(step.get("name") or "").endswith(suffix):
            return step
    return None


def _component_edges(graph: dict) -> list[tuple[str, str]]:
    """架构图只连构造参数上写明的类型，不把每个方法画成节点。"""
    edges: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in ((graph.get("architecture") or {}).get("bindings") or [])[:3]:
        owner = str(item.get("class") or "")
        for param in item.get("parameters") or []:
            typed = str(param.get("type") or "")
            key = (owner, typed)
            if owner and typed and key not in seen:
                seen.add(key)
                edges.append(key)
    return edges


def _architecture_lines(graph: dict, locale: str) -> list[str]:
    arch = graph.get("architecture") or {}
    lines = ["", "## Architecture" if locale == "en" else "## 系统架构"]
    parts = graph.get("parts") or []
    if not parts:
        lines.append("入口创建了哪些核心对象：未知。")
    else:
        for part in parts[:4]:
            duty = (part.get("methods") or [""])[0]
            role = f"负责 `{duty}`" if duty else "职责要看流程里谁调用它"
            lines.append(f"- `{part.get('name')}`（`{part.get('type_name') or '未知'}`）{role}。")
    bindings = arch.get("bindings") or []
    if bindings:
        item = bindings[0]
        params = "、".join(f"`{param['name']}` 的类型是 `{param['type']}`" for param in item["parameters"])
        lines.append(
            f"`{item['class']}` 创建时接收 {params}（`{item['path']}:{item['line']}`）。"
            "协作靠这些类型上的方法，不靠某一个写死的类名。"
        )
    else:
        lines.append("组件之间如何传递对象：未知。")
    edges = _component_edges(graph)
    if edges:
        lines.extend(_mermaid(edges))
    if arch.get("registries"):
        lines.append("配置里的短名选择具体实现。完整名单在 JSON。")
    fallback = graph.get("model_fallback") or {}
    if fallback.get("class_name") and fallback.get("path"):
        lines.append(
            f"未指定模型类时，默认实现是 `{fallback['class_name']}`"
            f"（`{fallback['path']}:{fallback.get('line')}`）。"
        )
    return lines


def _table_role_en(name: str) -> str:
    if "AGENT" in name:
        return "Agents"
    if "ENVIRONMENT" in name:
        return "Environments"
    if "MODEL" in name:
        return "Models"
    return name


def _table_role(name: str) -> str:
    if "AGENT" in name:
        return "代理可以换成"
    if "ENVIRONMENT" in name:
        return "环境可以换成"
    if "MODEL" in name:
        return "模型可以换成"
    return name


def _boundary_text(graph: dict, locale: str) -> str:
    """用已经提取到的函数说明三段职责。没有对应步骤时不编职责。"""
    agent = _step_named(graph, ".run")
    query = _step_named(graph, "Agent.query") or _step_named(graph, ".query")
    execute = _step_named(graph, "execute_actions")
    if not agent or not query or not execute:
        if locale == "en":
            return "Model, Environment and Agent interfaces exist. Which function calls which: unknown."
        return "存在 Model、Environment、Agent 接口。具体由哪个函数调用哪个函数：未知。"
    limit = next(
        (
            item.get("text")
            for item in query.get("conditions") or []
            if "cost_limit" in str(item.get("text")) or "step_limit" in str(item.get("text"))
        ),
        "",
    )
    calls = "、".join(f"`{item['name']}`" for item in (execute.get("calls") or [])[:3])
    if locale == "en":
        text = (
            f"`{agent['name']}` (`{agent['path']}:{agent['line']}`) owns the loop. "
            f"`{query['name']}` passes messages to the model. "
            f"`{execute['name']}` calls {calls or 'the environment'}."
        )
    else:
        text = (
            f"`{agent['name']}`（`{agent['path']}:{agent['line']}`）负责循环。"
            f"`{query['name']}` 把消息交给模型。"
            f"`{execute['name']}` 的调用是 {calls or '未知'}。"
        )
    if limit:
        where = f"`{query['path']}:{query['line']}`"
        if locale == "en":
            text += f" Limit check in {where}: `{limit}`."
        else:
            text += f"执行限制写在 {where}：`{limit}`。"
    if locale == "en":
        text += " Registries below can replace the concrete model or environment class. The replacement must provide the same method the loop calls."
    else:
        text += "替换表里的短名可以换成另一个模型类或环境类。换上去的类必须实现循环里实际调用的方法，否则这一步对不上。"
    return text


_EXECUTION_LABELS = {
    "initial_messages": "初始消息",
    "messages_to_model": "消息交给模型",
    "model_return": "模型返回",
    "parse_action": "解析动作",
    "action_to_env": "动作交给环境",
    "observation_writeback": "观察写回",
    "continue_stop": "继续或停止",
    "cost_and_calls": "花费和调用次数",
}


def _public_steps(flow: list[dict]) -> list[dict]:
    """流程图用已经提取到的公开函数。下划线开头的辅助函数不占节点。"""
    return [
        step
        for step in flow
        if not str(step.get("name") or "").split(".")[-1].startswith("_")
    ]


_FLOW_STEPS = {"run", "step", "query", "execute", "execute_actions", "forward", "save", "__call__"}


def _stop_links(graph: dict) -> list[str]:
    """同一种捕获只留一条，用来说明任务如何结束。"""
    seen: set[str] = set()
    rows = []
    for link in graph.get("exception_links") or []:
        text = str(link)
        match = re.search(r"捕获 `([^`]+)`", text)
        key = match.group(1) if match else text
        if key in seen:
            continue
        seen.add(key)
        rows.append(text)
    return rows[:3]


def _mechanism_titles(execution: dict | None) -> list[str]:
    """阶段标题只作机制名。函数名和构造细节不进流程图。"""
    titles = []
    if not execution or not execution.get("ok"):
        return titles
    for item in execution.get("items") or []:
        title = str(item.get("id") or "").split("：")[0].split(".")[-1].strip()
        if not title or title.startswith("_") or "构造" in title:
            continue
        if title not in titles:
            titles.append(title)
        if len(titles) >= 4:
            break
    return titles


def _mentions_functions(text: str, graph: dict) -> bool:
    """两处以上点名执行流里的函数，就仍是函数流水账。"""
    hits = 0
    for step in graph.get("execution_flow") or []:
        if not isinstance(step, dict):
            continue
        short = str(step.get("name") or "").split(".")[-1]
        if len(short) < 4 or short.startswith("_"):
            continue
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(short)}(?![A-Za-z0-9_])", text):
            hits += 1
            if hits >= 2:
                return True
    return False


def _too_specific(text: str, graph: dict) -> bool:
    """字段、赋值和函数名不属于主报告。"""
    if _mentions_functions(text, graph):
        return True
    return any(mark in text for mark in ("+=", "self.", "字段", "角色为", "异常分支", "补记"))


def _mechanism_edges(graph: dict, execution: dict | None) -> list[tuple[str, str]]:
    """流程图用机制名或组件顺序，不把每个函数画成节点。"""
    titles = _mechanism_titles(execution)
    if len(titles) >= 2:
        return list(zip(titles, titles[1:]))
    bindings = ((graph.get("architecture") or {}).get("bindings") or [])[:1]
    if not bindings:
        return []
    owner = str(bindings[0].get("class") or "")
    types = [str(param.get("type") or "") for param in bindings[0].get("parameters") or [] if param.get("type")]
    nodes = [node for node in (owner, *types, "停止") if node]
    return [(left, right) for left, right in zip(nodes, nodes[1:]) if left != right]


def _mechanism_evidence(graph: dict, execution: dict | None) -> list[str]:
    """一段机制只在末尾附少量行号。调用处不能代替函数体内的行为。"""
    points: list[str] = []
    limits = (execution or {}).get("limits") or {}
    packets = []
    if limits.get("fact") or limits.get("evidence"):
        packets.append({"fact": limits.get("fact") or "", "evidence": limits.get("evidence") or []})
    if execution and execution.get("ok"):
        for item in execution.get("items") or []:
            short = str(item.get("id") or "").split("：")[0].split(".")[-1]
            if short.startswith("_"):
                continue
            packets.append(item)
    for item in packets:
        found, _note = _ground_evidence(item, graph)
        for point in found:
            if point not in points:
                points.append(point)
            if len(points) >= 3:
                return points
    return points


def _run_lines(graph: dict, locale: str, execution: dict | None = None) -> list[str]:
    lines = ["", "## Runtime" if locale == "en" else "## 核心机制"]
    flow = [step for step in graph.get("execution_flow") or [] if isinstance(step, dict) and step.get("name")]
    overview = ((execution or {}).get("overview") or "").strip()
    titles = _mechanism_titles(execution)
    if not flow and not overview and len(titles) < 2:
        lines.append("核心机制：未知。")
        return lines
    sentences = []
    if overview and not _too_specific(overview, graph):
        sentences = [part.strip() for part in overview.split("。") if part.strip() and not _too_specific(part, graph)]
    if sentences:
        lines.append("。".join(sentences[:3]) + "。")
    elif len(titles) >= 2:
        lines.append("一次执行经过：" + "、".join(titles) + "。")
    elif graph.get("primary_command"):
        lines.append(f"任务从命令 `{graph['primary_command']}` 进入。")
    elif flow:
        step = (_public_steps(flow) or flow)[0]
        lines.append(f"已提取到的入口是 `{step.get('name')}`（`{step.get('path')}:{step.get('line')}`）。")
    edges = _mechanism_edges(graph, execution)
    if edges:
        lines.extend(_mermaid(edges))
    limits = (execution or {}).get("limits") or {}
    fact = str(limits.get("fact") or "")
    if fact and not _too_specific(fact, graph) and "停止" not in "\n".join(lines):
        lines.append(fact.split("。")[0] + "。")
    elif (titles or overview) and "停止" not in "\n".join(lines):
        lines.append("任务完成或达到限制时，执行停止。")
    points = "、".join(f"`{point}`" for point in _mechanism_evidence(graph, execution))
    if points:
        lines.append(f"证据：{points}。")
    return lines


def _call_target(target: str, names: list[str]) -> str:
    """只有唯一一个同名步骤才连线。多个同名或对不上时不猜测。"""
    if not target:
        return ""
    exact = [name for name in names if name == target]
    if len(exact) == 1:
        return exact[0]
    short = target.split(".")[-1]
    hits = [name for name in names if name.split(".")[-1] == short]
    if len(hits) == 1:
        return hits[0]
    return ""


def _receiver_type(graph: dict, owner: str, attr: str) -> str:
    """只用构造参数上已经写明的类型。没有注解就不猜。"""
    for item in (graph.get("architecture") or {}).get("bindings") or []:
        if item.get("class") != owner:
            continue
        for param in item.get("parameters") or []:
            if param.get("name") == attr and param.get("type"):
                return str(param["type"])
    return ""


def _confirmed_class(graph: dict, interface: str) -> str:
    """只有已经记录的默认实现才连到具体类。"""
    if interface != "Model":
        return ""
    return str((graph.get("model_fallback") or {}).get("class_name") or "")


def _call_targets(raw: str, source: str, names: list[str], graph: dict) -> list[str]:
    """self.model / self.env 先连到参数类型。同名函数不会把这条调用丢掉。"""
    parts = raw.split(".")
    if len(parts) == 3 and parts[0] == "self" and parts[1] in {"model", "env"}:
        owner = source.split(".", 1)[0] if "." in source else ""
        typed = _receiver_type(graph, owner, parts[1])
        if not typed:
            return [raw]
        interface = f"{typed}.{parts[2]}"
        targets = [interface]
        impl = _confirmed_class(graph, typed)
        concrete = f"{impl}.{parts[2]}" if impl else ""
        if concrete and concrete in names and concrete != interface:
            targets.append(concrete)
        return targets
    found = _call_target(raw, names)
    return [found] if found else []


def _collab_diagram(graph: dict) -> list[str]:
    """接口调用和具体实现分开。没有类型注解时保留调用原文。"""
    flow = [step for step in graph.get("execution_flow") or [] if isinstance(step, dict)]
    names = [str(step.get("name") or "") for step in flow]
    edges: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for step in flow:
        source = str(step.get("name") or "")
        for call in step.get("calls") or []:
            raw = str(call.get("name") or "")
            if not (raw.startswith("self.model.") or raw.startswith("self.env.")):
                continue
            targets = _call_targets(raw, source, names, graph)
            previous = source
            for target in targets:
                key = (previous, target)
                if previous and target and previous != target and key not in seen:
                    seen.add(key)
                    edges.append(key)
                previous = target
    if not edges:
        return ["代理、模型、环境之间的调用：未知。"]
    lines = _mermaid(edges)
    fallback = graph.get("model_fallback") or {}
    if fallback.get("class_name") and fallback.get("path"):
        lines.append(
            f"未指定模型类时，`Model` 的默认实现是 `{fallback['class_name']}`"
            f"（`{fallback['path']}:{fallback.get('line')}`）。配置换成别的类，就不是这个实现。"
        )
    return lines


def _mermaid(edges: list[tuple[str, str]]) -> list[str]:
    ids: dict[str, str] = {}
    body = ["", "```mermaid", "flowchart TB"]

    def node(label: str) -> str:
        if label not in ids:
            ids[label] = f"n{len(ids)}"
            body.append(f'  {ids[label]}["{label.replace(chr(34), "")}"]')
        return ids[label]

    body.extend(f"  {node(source)} --> {node(target)}" for source, target in edges[:12])
    body.extend(["```", ""])
    return body


def _call_diagram(flow: list[dict], graph: dict | None = None) -> list[str]:
    """只画正文这些函数之间已经提取到的调用，不按遍历顺序连线。"""
    names = [str(step.get("name") or "") for step in flow]
    edges: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for step in flow:
        source = str(step.get("name") or "")
        for call in step.get("calls") or []:
            previous = source
            for target in _call_targets(str(call.get("name") or ""), source, names, graph or {}):
                key = (previous, target)
                if previous and target and previous != target and key not in seen:
                    seen.add(key)
                    edges.append(key)
                previous = target
    if not edges:
        cited = "、".join(
            f"`{step.get('name')}`（`{step.get('path')}:{step.get('line')}`）" for step in flow[:8]
        )
        return ["这些函数之间的调用关系：未知。涉及：" + (cited or "未知") + "。"]
    return _mermaid(edges)


_KEY_WORDS = ("保存", "完成", "费用", "成本", "花费", "异常", "提交", "解析", "exit")


def _stage_short(item: dict) -> str:
    title = str(item.get("id") or "")
    return title.split("：")[0].strip().split(".")[-1]


def _prose_stages(items: list[dict]) -> tuple[list[dict], list[dict]]:
    """下划线函数默认不写成小节。保存、完成、费用、解析这类机制留在正文。"""
    prose: list[dict] = []
    rest: list[dict] = []
    for item in items:
        private = _stage_short(item).startswith("_")
        text = f"{item.get('id') or ''} {item.get('fact') or ''}"
        if private and not any(word in text for word in _KEY_WORDS):
            rest.append(item)
        else:
            prose.append(item)
    return prose, rest


def _citation_span(point: str) -> tuple[str, int, int] | None:
    match = re.fullmatch(r"(.+):(\d+)(?:-(\d+))?", str(point).strip())
    if not match:
        return None
    start = int(match.group(2))
    end = int(match.group(3) or start)
    return match.group(1).replace("\\", "/"), start, end


def _covers(step: dict, point: str) -> bool:
    span = _citation_span(point)
    if not span:
        return False
    path, start, end = span
    begin = int(step.get("line") or 0)
    finish = int(step.get("end") or begin)
    return path == str(step.get("path") or "").replace("\\", "/") and begin <= start and end <= finish


def _body_points(step: dict) -> list[str]:
    """函数体内的写入、比较和抛出。调用别的函数的那一行不算行为本身。"""
    path = step.get("path")
    points = []
    for call in step.get("calls") or []:
        name = str(call.get("name") or "")
        if name.startswith("self.") or name in {"serialize"}:
            continue
        if any(mark in name for mark in ("write_text", "mkdir", "dumps", "json.dumps")):
            points.append(f"{path}:{call.get('line')}")
    for item in step.get("strings") or []:
        if item.get("line"):
            points.append(f"{path}:{item['line']}")
    for item in step.get("raises") or []:
        if item.get("line"):
            points.append(f"{path}:{item['line']}")
    if not points and step.get("line"):
        points.append(f"{path}:{step['line']}")
    return points


def _watched_steps(fact: str, graph: dict) -> list[dict]:
    text = fact or ""
    wanted = set()
    if any(word in text for word in ("保存", "写入", "轨迹", "serialize")):
        wanted.update({"save", "serialize"})
    if any(word in text for word in ("完成", "提交", "结束条件", "COMPLETE")):
        wanted.add("_check_finished")
    if not wanted:
        return []
    found = []
    for step in graph.get("execution_flow") or []:
        short = str(step.get("name") or "").split(".")[-1]
        if short in wanted:
            found.append(step)
    return found


def _call_sites(graph: dict, shorts: set[str]) -> set[tuple[str, int]]:
    sites = set()
    for step in graph.get("execution_flow") or []:
        if str(step.get("name") or "").split(".")[-1] in shorts:
            continue
        path = str(step.get("path") or "").replace("\\", "/")
        for call in step.get("calls") or []:
            if str(call.get("name") or "").split(".")[-1] in shorts:
                sites.add((path, int(call.get("line") or 0)))
    return sites


def _ground_evidence(item: dict, graph: dict) -> tuple[list[str], str]:
    """重要行为的行号必须落在函数体内。调用处不能代替，其它行号仍保留。"""
    evidence = [str(point) for point in (item.get("evidence") or []) if str(point).strip()]
    watched = _watched_steps(str(item.get("fact") or ""), graph)
    if not watched:
        return evidence[:4], ""
    shorts = {str(step.get("name") or "").split(".")[-1] for step in watched}
    sites = _call_sites(graph, shorts)
    kept = []
    for point in evidence:
        span = _citation_span(point)
        if span and (span[0], span[1]) in sites:
            continue
        kept.append(point)
    inside = [point for point in kept if any(_covers(step, point) for step in watched)]
    note = ""
    if not inside:
        for step in watched:
            for point in _body_points(step):
                if point not in kept:
                    kept.insert(0, point)
                    inside.append(point)
        note = "调用处已换成函数体内的行。" if inside else ""
        if not inside:
            return [], "函数体里对不上这些行为的行号：未知。"
    ordered = inside + [point for point in kept if point not in inside]
    return ordered[:6], note


def _move_behavior_cites(text: str, graph: dict) -> str:
    """介绍里把保存、完成条件的行号挪到函数体内。落在体外的行号不保留。"""

    def one(line: str) -> str:
        watched = _watched_steps(line, graph)
        if not watched:
            return line
        body = []
        for step in watched:
            for point in _body_points(step):
                if point not in body:
                    body.append(point)
        if not body:
            return line

        def repl(match: re.Match) -> str:
            point = match.group(0)
            if any(_covers(step, point) for step in watched):
                return point
            return body[0]

        return re.sub(r"[A-Za-z0-9_./\\-]+\.py:\d+(?:-\d+)?", repl, line)

    return "\n".join(one(line) for line in text.splitlines())


def _stage_lines(item: dict, graph: dict | None = None) -> list[str]:
    title = _EXECUTION_LABELS.get(item.get("id"), item.get("id"))
    fact = (item.get("fact") or "").strip()
    if not fact or "构造" in str(title) or "__init__" in fact[:48]:
        return []
    parts = [part.strip() for part in fact.split("。")[0].split("，") if part.strip()]
    sentence = "，".join(parts[:2]) if parts else fact
    if not sentence.endswith("。"):
        sentence += "。"
    evidence, note = _ground_evidence(item, graph or {})
    points = "、".join(f"`{point}`" for point in evidence[:2])
    if points:
        return [f"{title}：{sentence}证据：{points}。"]
    if note:
        return [f"{title}：{sentence}{note}"]
    return [f"{title}：{sentence}"]


def _execution_note(execution: dict | None, locale: str, graph: dict | None = None) -> list[str]:
    if not execution:
        if locale == "en":
            return ["", "Model explanation: unknown."]
        return ["", "模型没有根据这些步骤作说明。"]
    if not execution.get("ok"):
        reason = execution.get("text") or "未知"
        if locale == "en":
            return ["", f"Model explanation was not used. {reason}"]
        return ["", f"模型说明没有采用。{reason}"]
    prose, _rest = _prose_stages(execution.get("items") or [])
    lines = ["", "下面按执行顺序说明主流程和关键机制。没有证据的内容标为未知。" if locale != "en" else "Stages below cite the source that was shown."]
    for item in prose:
        lines.extend(_stage_lines(item, graph))
    return lines


def _reading_list(execution: dict | None, deeper: list[dict]) -> list[str]:
    _prose, rest = _prose_stages((execution or {}).get("items") or [])
    rows = []
    seen: set[str] = set()
    for item in [*rest, *deeper]:
        points = "、".join(f"`{point}`" for point in (item.get("evidence") or [])[:2])
        label = str(item.get("id") or "未命名")
        line = f"- {label}" + (f"：{points}" if points else "：未知")
        if line not in seen:
            seen.add(line)
            rows.append(line)
    return rows


def _design_change_lines(graph: dict, *, with_heading: bool = True) -> list[str]:
    """选择表的前后差异。提交说明单独标出，不写成原因。"""
    lines: list[str] = []
    if with_heading:
        lines.extend(
            [
                "",
                "## 设计变更",
                "只比较三张替换表里的短名字。提交说明写在下面，原因标为未知。",
            ]
        )
    else:
        lines.append("只比较三张替换表里的短名字。提交说明写在下面，原因标为未知。")
    items = graph.get("design_changes") or []
    if not items:
        lines.append("- 未知。没有读到选择表。")
        return lines
    for item in items:
        if item.get("status"):
            lines.append(f"- `{item['table']}`：{item['status']}（`{item['path']}`）。")
            continue
        short = item["commit_id"][:12]
        lines.append(
            f"- `{item['table']}` 最近一次内容变化是 `{short}`。提交说明：{item['subject']}。原因：未知。（`{item['path']}`）"
        )
        for row in item.get("added") or []:
            lines.append(f"  - 新增 `{row['key']}` → `{row['value']}`")
        for row in item.get("removed") or []:
            lines.append(f"  - 删除 `{row['key']}` → `{row['value']}`")
        for row in item.get("changed") or []:
            lines.append(f"  - `{row['key']}` 从 `{row['before']}` 改为 `{row['after']}`")
        for note in item.get("now") or []:
            lines.append(f"  - {note}")
    return lines


def normalize_citations(repo_path: str, text: str, known: list[str] | None = None) -> str:
    """把唯一能对上的短文件名改回仓库内路径。对上多个或根本没有时保持原样。"""
    known = [item.replace("\\", "/") for item in (known or [])]

    def resolve(path: str) -> str | None:
        path = path.replace("\\", "/")
        if path in known:
            return path
        hits = [item for item in known if item.endswith("/" + path)]
        if len(hits) == 1:
            return hits[0]
        if hits or "/" in path or "\\" in path:
            return None
        found = []
        root = Path(repo_path)
        if root.is_dir():
            for file in root.rglob(path):
                if not file.is_file() or file.name in SKIP_FILES or any(part in SKIP_DIRS for part in file.parts):
                    continue
                found.append(file.relative_to(root).as_posix())
                if len(found) > 1:
                    return None
        return found[0] if len(found) == 1 else None

    def replace(match: re.Match) -> str:
        resolved = resolve(match.group(1))
        if not resolved:
            return match.group(0)
        end = match.group(3)
        if end:
            return f"{resolved}:{match.group(2)}-{end}"
        return f"{resolved}:{match.group(2)}"

    return re.sub(
        r"(?<![\w./\\-])([A-Za-z0-9_./\\-]+\.(?:py|md|toml)):(\d+)(?:-(\d+))?",
        replace,
        text,
    )


def align_markdown_citations(repo_path: str, text: str) -> str:
    """Markdown 引用必须能在所写行里找到反引号中的原文。对不上就改成未知。"""

    def one(line: str) -> str:
        cites = list(re.finditer(r"([A-Za-z0-9_./\\-]+\.md):(\d+)(?:-(\d+))?", line))
        if not cites:
            return line
        snippets = re.findall(r"`([^`]{8,160})`", line)
        if not snippets:
            return "未知：引用没有附上该行原文。"
        rewritten = line
        bad = []
        for match in cites:
            path = match.group(1).replace("\\", "/")
            start = int(match.group(2))
            end = int(match.group(3) or start)
            label = match.group(0)
            file = Path(repo_path) / path
            if not file.is_file():
                bad.append(f"{label} 文件不存在")
                continue
            rows = file.read_text(encoding="utf-8", errors="replace").splitlines()
            body = "\n".join(rows[start - 1 : end]) if 1 <= start <= end <= len(rows) else ""
            if body.strip() and any(snippet in body for snippet in snippets):
                continue
            owners = [
                index
                for index, row in enumerate(rows, start=1)
                if any(snippet in row for snippet in snippets)
            ]
            if len(owners) == 1:
                rewritten = rewritten.replace(label, f"{path}:{owners[0]}", 1)
                continue
            if not body.strip():
                bad.append(f"{label} 是空白行，原文也不能唯一对上")
            else:
                bad.append(f"{label} 原文对不上")
        if bad:
            return "未知：引用和源码对不上（" + "；".join(bad) + "）。"
        return rewritten

    return "\n".join(one(line) for line in text.splitlines())


def line_problems(repo_path: str, text: str) -> list[str]:
    """只检查路径和行号有没有落在文件里。对得上也不表示那句话写对了。"""
    problems = []
    seen: set[tuple[str, int, int]] = set()
    for match in re.finditer(r"([A-Za-z0-9_./\\-]+\.(?:py|md|toml)):(\d+)(?:-(\d+))?", text):
        path = match.group(1).replace("\\", "/")
        start = int(match.group(2))
        end = int(match.group(3) or start)
        key = (path, start, end)
        if key in seen:
            continue
        seen.add(key)
        label = f"{path}:{start}" if end == start else f"{path}:{start}-{end}"
        file = Path(repo_path) / path
        if not file.is_file():
            problems.append(f"{label} 文件不存在")
            continue
        count = len(file.read_text(encoding="utf-8", errors="replace").splitlines())
        if start < 1 or end < start or end > count:
            problems.append(f"{label} 超出文件 {count} 行")
    return problems


def _hunk_lines(before: list[str], after: list[str]) -> list[str]:
    lines = []
    if not before and not after:
        lines.append("  - 这次修改的前后差异：未知。没有读到增删行。")
        return lines
    if before:
        for line in before:
            lines.append(f"    - 变更前：`{line}`")
    else:
        lines.append("    - 变更前：这几段没有删掉已有的行。")
    if after:
        for line in after:
            lines.append(f"    - 变更后：`{line}`")
    else:
        lines.append("    - 变更后：这几段没有新增行。")
    return lines


def _history_lines(graph: dict) -> list[str]:
    """新增源文件，以及测试和实现被同一次提交修改。原因保持未知。"""
    lines = [
        "",
        "## 代码变更",
        "这里只写文件差异能确定的事。提交说明不是原因。是不是缺陷修复，没有足够证据时标为未知。",
    ]
    events = graph.get("history_events") or []
    if not events:
        lines.append("- 未知。最近的提交里没有看到新增源文件，也没有看到测试和实现被同时修改。")
        return lines
    for event in events:
        short = event["commit_id"][:12]
        if event["kind"] == "new_file":
            names = "、".join(f"`{name}`" for name in event.get("names") or []) or "没有顶层类或函数"
            lines.append(
                f"- 新增源文件 `{event['path']}`，提交 `{short}`。当时出现 {names}。提交说明：{event['subject']}。原因：未知。"
            )
            if event.get("doc"):
                lines.append(f"  - 文件开头的作者说明：{event['doc']}")
            if event.get("present"):
                lines.append("  - 当前版本里这个文件还在。")
            else:
                lines.append("  - 当前版本里这个文件已经不在。")
            later = event.get("later")
            if later:
                lines.append(
                    f"  - 新增之后还改过。最近一次是 `{later['commit_id'][:12]}`。提交说明：{later['subject']}。原因：未知。"
                )
                lines.extend(_hunk_lines(later.get("before") or [], later.get("after") or []))
            else:
                lines.append("  - 已读的历史里，这个文件新增之后没有再被修改。")
        else:
            added = "、".join(f"`{name}`" for name in event.get("added") or []) or "没有"
            removed = "、".join(f"`{name}`" for name in event.get("removed") or []) or "没有"
            lines.append(
                f"- 测试 `{event['path']}` 和实现 `{event['source_path']}` 在提交 `{short}` 里一起被修改。"
                f"测试里新增的顶层名字：{added}。删除的顶层名字：{removed}。"
                f"提交说明：{event['subject']}。是否为缺陷修复：未知。"
            )
            checks = event.get("checks") or []
            if checks:
                lines.append("  - 新增测试里写出的检查。这只说明测试在看什么，不是根因。")
                for line in checks:
                    lines.append(f"    - `{line}`")
            else:
                lines.append("  - 新增测试里没有读到 assert。测试在检查什么：未知。")
            before = event.get("before") or []
            after_lines = event.get("after") or []
            if before or after_lines:
                lines.append(f"  - 实现文件前几段差异（`{event['source_path']}`）。这不是原因。")
                lines.extend(_hunk_lines(before, after_lines))
            else:
                lines.append("  - 实现文件的前后差异：未知。没有读到增删行。")
            still = event.get("still") or []
            if event.get("added"):
                if still:
                    names = "、".join(f"`{name}`" for name in still)
                    lines.append(f"  - 当前版本里这些测试名还在：{names}。")
                else:
                    lines.append("  - 当前版本里，当时新增的测试名已经不在。")
    return lines


def _line_check_lines(repo_path: str, description_check, motive_check, architecture_check) -> list[str]:
    """核对模型写下的路径和行号是否落在文件里。"""
    lines = ["", "## 行号核对", "这里只检查行号有没有超出文件。对得上，也不表示那句话和该行的意思一致。"]
    texts = []
    for item in (description_check, motive_check, architecture_check):
        if not item:
            continue
        if item.get("text"):
            texts.append(item["text"])
        if item.get("requirements"):
            texts.append(item["requirements"])
    if not repo_path or not texts:
        lines.append("- 未知。没有可核对的模型回复。")
        return lines
    problems = []
    for text in texts:
        problems.extend(line_problems(repo_path, text))
    if problems:
        lines.append("- 这些行号对不上当前文件：")
        for item in problems[:12]:
            lines.append(f"  - {item}")
        return lines
    lines.append("- 抽到的路径和行号都落在当前文件里。")
    return lines


_SECTION_HEADS = (
    "解决的问题",
    "面向的用户",
    "核心功能",
    "主要需求",
    "可选思路",
    "当前设计",
    "对比",
    "机制",
    "收益",
    "代价",
    "结论",
)


def _marked_lines(text: str, heading: str) -> list[str]:
    rows = []
    take = False
    for line in (text or "").splitlines():
        stripped = line.strip().lstrip("-").strip()
        if any(stripped.startswith(head) for head in _SECTION_HEADS):
            if stripped.startswith(heading):
                take = True
                rest = stripped[len(heading) :].lstrip("：: ")
                if rest:
                    rows.append(rest)
                continue
            if take:
                break
            continue
        if take and stripped and not stripped.startswith("结论："):
            rows.append(stripped)
    return rows


def _keep_fact(line: str) -> bool:
    if line.startswith("未知"):
        return False
    if "原文对不上" in line or "引用没有附上" in line:
        return False
    if any(token in line for token in ("思路一", "思路二", "思路三", "相对思路")):
        return False
    return True


def _opening(text: str) -> str:
    paragraph = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            if paragraph:
                break
            continue
        if stripped.startswith("结论：") or stripped in {"证据：", "证据:"} or stripped.startswith("-"):
            break
        paragraph.append(stripped)
    return "".join(paragraph)


def _headed(text: str, heading: str) -> str:
    heads = _SECTION_HEADS
    rows = []
    take = False
    for line in (text or "").splitlines():
        stripped = line.strip().lstrip("-").strip()
        if any(stripped.startswith(head) for head in heads):
            if stripped.startswith(heading):
                take = True
                rest = stripped[len(heading) :].lstrip("：: ")
                if rest:
                    rows.append(rest)
                continue
            if take:
                break
            continue
        if take and stripped:
            rows.append(stripped)
    return " ".join(rows).strip()


def _summary_lines(manifest: dict, graph: dict, locale: str, description_check: dict | None, requirements: str = "") -> list[str]:
    lines = ["## Summary" if locale == "en" else "## 项目介绍"]
    desc = (manifest.get("description") or "").strip()
    if desc:
        lines.append(desc)
    text = (description_check or {}).get("text") or ""
    opening = _opening(text) if description_check and description_check.get("ok") and _adopted(text) else ""
    if opening and opening != desc:
        lines.append(opening)
    problem = next((row for row in _marked_lines(requirements, "解决的问题") if _keep_fact(row) and "(" not in row and "`" not in row), "")
    if problem and problem != desc and problem not in opening:
        lines.append(problem if problem.endswith("。") else problem + "。")
    scripts = manifest.get("scripts") or {}
    command = str(graph.get("primary_command") or "")
    if command and command in scripts:
        lines.append(f"使用方式：`{command}` → `{scripts[command]}`。")
    elif scripts:
        name, target = sorted(scripts.items())[0]
        lines.append(f"使用方式：`{name}` → `{target}`。")
    elif not desc and not opening:
        lines.append("项目是什么、从哪里进入：未知。")
    return lines


def _feature_lines(requirements: str) -> list[str]:
    lines = ["", "## 核心功能"]
    feature = _headed(requirements, "核心功能")
    lines.append(feature or "各项功能分别解决什么问题：未知。")
    return lines


def _usage_lines(manifest: dict, graph: dict) -> list[str]:
    lines = ["", "## 使用与扩展"]
    scripts = manifest.get("scripts") or {}
    if scripts:
        shown = "、".join(f"`{name}` → `{target}`" for name, target in sorted(scripts.items()))
        lines.append(f"启动：{shown}。")
    else:
        lines.append("如何启动：未知。")
    if (graph.get("architecture") or {}).get("registries"):
        lines.append("扩展：改配置中的短名字，换成注册表里的另一个实现。例子见「系统架构」。")
    else:
        lines.append("如何扩展：未知。")
    return lines


def _design_rows(text: str) -> list[str]:
    rows = [row for heading in ("收益", "代价") for row in _marked_lines(text, heading) if _keep_fact(row)]
    if rows:
        return rows[:4]
    for heading in ("当前设计", "对比"):
        rows.extend(row for row in _marked_lines(text, heading) if _keep_fact(row))
    return rows[:4]


def _motive_lines(motive_check: dict | None, locale: str, architecture_check: dict | None = None, graph: dict | None = None, requirements: str = "") -> list[str]:
    lines = ["", "## 设计分析" if locale != "en" else "## Design"]
    text = (motive_check or {}).get("text") or ""
    if motive_check and motive_check.get("ok") and _adopted(text):
        verdict = text.strip().splitlines()[-1]
        opening = _opening(text)
        if "作者说明" in verdict or "作者说明" in text[:80]:
            lines.append("动机：作者明确说明。" + (opening or ""))
        elif "推断" in verdict:
            lines.append("动机：这是根据源码做出的推断，作者没有写明。" + (opening or ""))
        elif opening:
            lines.append("动机：" + opening)
        else:
            lines.append("动机：未知。")
    else:
        lines.append("动机：未知。")
    compared = (architecture_check or {}).get("text") or ""
    if architecture_check and architecture_check.get("ok") and _adopted(compared):
        design = _opening(compared) or " ".join(_marked_lines(compared, "机制")[:2])
        cut = len(design)
        for mark in ("收益", "代价"):
            at = design.find(mark)
            if at != -1:
                cut = min(cut, at)
        design = design[:cut].rstrip("，；、 ")
        if design:
            lines.append("设计：" + design + ("。" if not design.endswith("。") else ""))
        kept = graph or {}
        raw_benefits = [row for row in _marked_lines(compared, "收益") if _keep_fact(row)]
        raw_costs = [row for row in _marked_lines(compared, "代价") if _keep_fact(row)]
        benefits = [row for row in raw_benefits if not _too_specific(row, kept)][:2]
        costs = [row for row in raw_costs if not _too_specific(row, kept)][:2]
        if not raw_benefits and not raw_costs:
            benefits = [row for row in _design_rows(compared)[:2] if not _too_specific(row, kept)]
            costs = [row for row in _design_rows(compared)[2:4] if not _too_specific(row, kept)]
        if benefits:
            lines.append("收益：" + " ".join(benefits))
        if costs:
            lines.append("代价：" + " ".join(costs))
    limits = [
        row if row.endswith("。") else row + "。"
        for row in _marked_lines(requirements, "主要需求")
        if _keep_fact(row) and any(word in row for word in ("上限", "限制", "失败", "错误", "退出"))
    ][:1]
    if limits:
        lines.append("限制：" + limits[0])
    return lines


def _limit_lines(graph: dict, motive_check, architecture_check, execution_check, locale: str, requirements: str = "") -> list[str]:
    lines = ["", "## 限制与风险" if locale != "en" else "## Limits"]
    confirmed = []
    for row in _marked_lines(requirements, "主要需求"):
        if _keep_fact(row) and any(word in row for word in ("上限", "限制", "失败", "错误", "退出")):
            confirmed.append(row if row.endswith("。") else row + "。")
    unknown = []
    if not graph.get("execution_flow"):
        unknown.append("核心执行过程：未知。")
    if execution_check and not execution_check.get("ok"):
        unknown.append("执行过程的说明没有采用。")
    for item in (execution_check or {}).get("items") or []:
        gap = (item.get("unknown") or "").strip()
        if gap:
            label = _EXECUTION_LABELS.get(item.get("id"), item.get("id"))
            unknown.append(f"{label}：{gap}")
    if not confirmed and _stop_links(graph):
        confirmed.append("任务会因核心流程里的这些异常而停止。")
    for row in confirmed[:3]:
        lines.append(f"- 已确认：{row}")
    for row in unknown[:3]:
        lines.append(f"- 证据不足：{row}")
    if len(lines) == 2:
        lines.append("- 没有读到影响使用的其他限制。")
    return lines


def format_user_project_analysis(
    repo_info: dict,
    manifest: dict,
    structure: dict,
    graph: dict,
    description_check: dict | None = None,
    motive_check: dict | None = None,
    architecture_check: dict | None = None,
    execution_check: dict | None = None,
) -> str:
    """项目理解报告。演进与行号细节见 JSON / analyze-evolution。"""
    name = manifest.get("name") or repo_info.get("remote_url") or repo_info["path"]
    locale = _locale(manifest)
    lines = [f"# {name}", f"`{repo_info['commit_id']}` `{repo_info['branch']}`", ""]
    repo = repo_info.get("path") or ""
    requirements = _move_behavior_cites(
        align_markdown_citations(repo, (architecture_check or {}).get("requirements") or ""),
        graph,
    )
    if description_check and description_check.get("text"):
        description_check = {**description_check, "text": align_markdown_citations(repo, description_check["text"])}
    if motive_check and motive_check.get("text"):
        motive_check = {**motive_check, "text": align_markdown_citations(repo, motive_check["text"])}
    if architecture_check and architecture_check.get("text"):
        architecture_check = {**architecture_check, "text": align_markdown_citations(repo, architecture_check["text"])}
    lines.extend(_summary_lines(manifest, graph, locale, description_check, requirements))
    lines.extend(_architecture_lines(graph, locale))
    lines.extend(_run_lines(graph, locale, execution_check))
    lines.extend(_motive_lines(motive_check, locale, architecture_check, graph, requirements))
    return "\n".join(lines) + "\n"

