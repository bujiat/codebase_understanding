"""项目演进报告：基于证据的行为前后对比，不是 git log 复述。"""

import re

from codeintel.application.evolution_deep import build_deep_events
from codeintel.indexing.evolution_summary_legacy import _is_maintenance, _plain_subject
from codeintel.repository.git_client import GitError, get_commit_info


def format_evolution_report(repo_info: dict, manifest: dict, graph: dict, *, commit: str | None = None) -> str:
    name = manifest.get("name") or repo_info.get("remote_url") or repo_info["path"]
    short = repo_info["commit_id"][:12]
    lines = [f"# {name} 项目演进", "", f"当前版本：`{short}`（`{repo_info['branch']}`）", "", "## 分析范围"]
    window = graph.get("evolution_window") or {}
    commits = window.get("commits") or []
    maint = sum(1 for meta in commits if _is_maintenance(meta, graph))
    if window.get("commit_count"):
        lines.append(
            f"**{window['commit_count']}** 条提交（{window['from_date']}～{window['to_date']}；{window.get('rule', '')}）"
        )
        lines.append(f"其中 **{maint}** 条是版本号、CI 或合并，下面不展开。")
    else:
        lines.append("提交窗口：未知。")
    lines.extend(_project_intro(manifest, graph))
    if graph.get("event_analyses"):
        lines.extend(_reader_report(graph))
    else:
        lines.extend(_deep_sections(graph))
    if commit:
        lines.extend(_specified_commit(graph, graph.get("repo_path") or repo_info["path"], commit))
    return "\n".join(lines) + "\n"


def _project_intro(manifest: dict, graph: dict) -> list[str]:
    """用项目描述和接口分工写简介，不粘贴 README，也不列调用路径。"""
    lines = ["", "## 项目介绍"]
    name = (manifest.get("name") or "").strip()
    brief = _brief_description((manifest.get("description") or "").strip(), name)
    interfaces = [item for item in (graph.get("architecture") or {}).get("interfaces") or [] if isinstance(item, dict)]
    duty = _duty_sentence(interfaces)
    who = name or "这个项目"
    sentence = f"{who} 要做的是 {brief}。{duty}" if brief else duty
    if not sentence:
        names = list(dict.fromkeys(item["name"] for item in interfaces if item.get("name")))[:4]
        sentence = f"运行时的基本分工是 {'、'.join(names)}。" if names else "项目配置里没有写它要解决的问题。"
    lines.append(sentence)
    return lines


_METHOD_DUTY = (
    ("query", "获取模型响应"),
    ("run", "组织任务执行流程"),
    ("execute", "与执行环境交互"),
    ("step", "推进单步执行"),
    ("forward", "调用工具"),
)


def _duty_sentence(interfaces: list[dict]) -> str:
    picked, used = [], set()
    for method, duty in _METHOD_DUTY:
        name = next((item["name"] for item in interfaces if item.get("name") and item["name"] not in used and method in (item.get("methods") or [])), "")
        if name:
            picked.append(f"{name} {duty}")
            used.add(name)
        if len(picked) == 3:
            break
    pattern = ("", "它通过 {0}。", "它通过 {0}，并由 {1}。", "它通过 {0}，由 {1}，并通过 {2}。")
    return pattern[len(picked)].format(*picked)


def _brief_description(description: str, name: str) -> str:
    text = " ".join(description.split()).rstrip("。.")
    folded = "".join(ch.lower() for ch in text if ch.isalnum())
    token = "".join(ch.lower() for ch in name if ch.isalnum())
    if name and text.lower().startswith(name.lower()):
        text = text[len(name):].lstrip(" :-—").strip()
    elif token and folded.startswith(token):
        for sep in (" - ", ": ", "：", "—"):
            if sep in text[: len(name) + 16]:
                text = text.split(sep, 1)[1].strip()
                break
    parts = [part.strip() for part in re.split(r"(?<=[.。])\s+", text) if part.strip()]
    return " ".join(parts[:2]).rstrip("。.")


def _reader_report(graph: dict) -> list[str]:
    from codeintel.application.change_event import theme_candidates
    from codeintel.application.event_analysis import explain_theme

    analyses = graph.get("event_analyses") or []
    events = graph.get("change_events") or []
    lines = ["", "## 演进概览"]
    for item in analyses:
        evidence = item.get("evidence") or {}
        title = _overview_sentence(item)
        if item.get("incomplete") or "调查不完整" in (item.get("unknowns") or []):
            title += "（调查未完成）"
        lines.append(f"- {title}（`{evidence.get('commit_id') or '未知'}`）。")
    lines.extend(["", "## 重要变更事件"])
    for index, item in enumerate(analyses, start=1):
        lines.extend(_analysis_event(graph, index, item))
    rows = graph.get("theme_rows") or theme_candidates(events)
    confirmed = [item for item in rows if item.get("confirmed")]
    if confirmed:
        lines.extend(["", "## 演进主题"])
        lines.extend(explain_theme(rows, analyses))
    lines.extend(_limit_lines(graph, analyses))
    return lines


def _limit_lines(graph: dict, analyses: list[dict]) -> list[str]:
    languages = set()
    truncated = False
    unrecognized = False
    for event in graph.get("change_events") or []:
        for item in event.get("files") or []:
            if not isinstance(item, dict):
                continue
            if item.get("patch_truncated"):
                truncated = True
            if item.get("role") == "unrecognized":
                unrecognized = True
            language = item.get("language") or ""
            if language and language != "python" and not item.get("symbol"):
                languages.add(language)
    bits = ["设计动机没有作者的单独说明，提交说明不能当作原因。完整文件、diff、断言和工具记录在 JSON。"]
    if any(item.get("source") == "model" for item in analyses):
        bits.append("模型整理过的段落，以 JSON 里的源码为准。")
    if languages:
        bits.append(f"{'、'.join(sorted(languages))} 没有符号索引，只读到了文件和 diff。")
    if unrecognized:
        bits.append("有的文件没能识别语言或结构，仍留在 JSON 里。")
    if truncated:
        bits.append("过长的 diff 有截断，后半段没有当成已分析。")
    if any(item.get("incomplete") or "调查不完整" in (item.get("unknowns") or []) for item in analyses):
        bits.append("调查不完整的事件，不能把以上内容当成完整分析。")
    return ["", "## 分析限制", "".join(bits)]


def _deep_sections(graph: dict) -> list[str]:
    deep = graph.get("deep_events") or build_deep_events(graph)
    overview = [f"- {event.get('kind', '变更')} · {event.get('area', '模块')}" for event in deep]
    events = [line for index, event in enumerate(deep, start=1) for line in _format_event(index, event)]
    return [
        "", "## 演进概览", *(overview or ["- 未知。窗口内没有从代码和测试归纳出的行为差异。"]),
        "", "## 重要变更事件", *(events or ["- 未知。"]),
        *_limit_lines(graph, []), *_llm_sections(graph),
    ]


def _llm_sections(graph: dict) -> list[str]:
    analysis = graph.get("evolution_analysis")
    if not analysis:
        return []
    if not analysis.get("ok"):
        return ["", "## 深度解读", f"- 模型解读未采用：{analysis.get('text', '未知')}"]
    body = analysis.get("text") or ""
    mermaid = analysis.get("mermaid") or ""
    prose = re.sub(r"```mermaid\s*\n.*?```", "", body, flags=re.DOTALL | re.IGNORECASE).strip()
    return ["", "## 深度解读", prose, "", "## 演进关系图", "```mermaid", mermaid, "```"]


def _overview_sentence(item: dict) -> str:
    feature = " ".join((item.get("feature") or "").split())
    if feature and not feature.startswith("同一次提交中的") and feature.count("/") < 2:
        return _short_clause(feature)
    symbol = (item.get("evidence") or {}).get("symbol") or ""
    if symbol:
        return f"`{symbol}` 的实现有改动"
    place = _key_place(item)
    return place or "一次代码变更"


def _short_clause(text: str, limit: int = 64) -> str:
    head = re.split(r"。", text, maxsplit=1)[0].strip()
    if "：" in head:
        lead = head.split("：", 1)[0].strip()
        if 8 <= len(lead) <= limit:
            return lead
    if len(head) <= limit:
        return head
    cut = head[:limit]
    idx = max(cut.rfind("，"), cut.rfind("；"), cut.rfind(","))
    if idx >= 16:
        return cut[:idx]
    return cut.rstrip("「“\"'（(")


def _show_code(text: str, limit: int = 72) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
    return cut.rstrip() + "…"


def _code_hint(item: dict) -> str:
    for line in list(item.get("added_lines") or []) + list(item.get("removed_lines") or []):
        text = " ".join(str(line).split())
        if text and not text.startswith(("#", "from ", "import ")):
            return text
    return ""


def _sentences(text: str, count: int = 2, limit: int = 220) -> str:
    compact = " ".join((text or "").split())
    if not compact:
        return ""
    parts = [part.strip() for part in re.split(r"(?<=。)", compact) if part.strip()]
    chosen = "".join(parts[:count]) if parts else compact
    if len(chosen) > limit and parts and len(parts[0]) <= limit:
        chosen = parts[0]
    if len(chosen) <= limit:
        return chosen
    cut = chosen[:limit]
    idx = max(cut.rfind("。"), cut.rfind("；"), cut.rfind("，"))
    if idx >= int(limit * 0.6):
        return cut[: idx + 1]
    return cut.rstrip() + "…"


_GENERIC_UNKNOWN = {
    "设计动机",
    "调查不完整",
    "当前工作区是否仍与目标提交一致",
    "没有符号索引的语言只做到文件和 diff",
    "有文件未能识别语言或结构",
    "部分 diff 已截断，未读入的后半段不能当已分析",
    "二进制文件没有文本行为",
}


def _status_line(item: dict) -> str:
    messages = {
        "changed": "当前版本仍有该符号，但正文已经不同，不能把这次提交后的行为说成现在的实现。",
        "missing": "当前版本已经没有该符号或文件。",
        "unknown": "未知。不能确认当前版本是否仍是这次提交后的行为。",
    }
    if item.get("head_relation") in messages:
        return messages[item["head_relation"]]
    if item.get("still_in_head") is False:
        return "当前版本里已看不到这次新增的文字，不能把当时的写法说成现在的实现。"
    return ""


def _commit_files(graph: dict, item: dict) -> list:
    evidence = item.get("evidence") or {}
    commit = (evidence.get("commit_id") or item.get("commit_id") or "")[:12]
    for event in graph.get("change_events") or []:
        if commit and (event.get("commit_id") or "")[:12] == commit:
            return event.get("files") or []
    return item.get("files") or []


def _key_place(item: dict) -> str:
    evidence = item.get("evidence") or {}
    path, symbol = evidence.get("path") or "", evidence.get("symbol") or ""
    if path and symbol:
        return f"`{path}` 的 `{symbol}`"
    return f"`{path}`" if path else ""


def _catalog(text: str) -> bool:
    """规则层按文件拼接的清单，不适合当正文。"""
    compact = " ".join((text or "").split())
    return bool(compact) and ("粒度 " in compact or compact.startswith("这次提交包含 ") or compact.count("。共 ") >= 2)


def _prose(text: str) -> str:
    compact = " ".join((text or "").split())
    if not compact or compact == "未知":
        return ""
    if compact.startswith("改前摘录") or compact.startswith("改后摘录"):
        return ""
    marker = "测试新增的检查："
    if marker in compact:
        compact = compact.split(marker, 1)[0].strip()
    return "" if _catalog(compact) else compact


def _useful_problem(text: str) -> str:
    compact = " ".join((text or "").split())
    if not compact or compact == "未知":
        return ""
    if compact.startswith("这是根提交"):
        return "这是第一笔提交，没有更早的版本可对照。"
    if compact.startswith("提交说明只是线索") or compact.startswith("提交说明里提到了问题线索"):
        return ""
    return _sentences(compact, 2, 360)


def _test_sentence(item: dict) -> str:
    lessons = " ".join((item.get("lessons") or "").split())
    if not lessons or lessons == "未知":
        return ""
    if any(phrase in lessons for phrase in ("没有识别到测试", "没有读到具体断言", "没有相关测试")):
        return ""
    prose = _prose(lessons)
    shown = "；".join(part.strip() for part in re.findall(r"验证([^；。]+)", prose)[:2] if part.strip())
    if shown:
        return f"测试验证了{shown}。"
    if prose:
        return _sentences(prose, 2, 280)
    if "测试新增的检查" in lessons:
        return "测试新增了断言，具体检查在 JSON。"
    return ""


def _local_limit(item: dict) -> str:
    bits = []
    relation = item.get("head_relation")
    if relation in ("changed", "missing") or (relation not in ("same", "text_only") and item.get("still_in_head") is False):
        bits.append(_status_line(item))
    text = next((row for row in item.get("unknowns") or [] if row and row not in _GENERIC_UNKNOWN and not row.startswith("设计动机")), "")
    if text:
        sentence = _compress_unknown(text)
        bits.append(sentence if sentence.startswith("还不能确定") or "尚未" in sentence else "还不能确定：" + sentence)
    return _sentences("".join(bit for bit in bits if bit), 1, 120)


def _compress_unknown(text: str) -> str:
    compact = text.rstrip("。")
    path = any(word in compact for word in ("加载", "调用方", "入口", "代码路径"))
    effect = any(word in compact for word in ("评测", "效果", "分数"))
    if path and effect:
        return "实际效果尚未验证，完整加载路径也未确认。"
    return compact + "。"


def _stated_change(item: dict) -> str:
    after = " ".join((item.get("after_behavior") or "").split())
    pre = re.sub(r"提交说明「[^」]*」", "", re.split(r"可能", item.get("limitation") or "", maxsplit=1)[0])
    quotes = re.findall(r"「([^」]{1,40})」", pre)[:2]
    old = f"旧表述涉及{'、'.join(f'「{quote}」' for quote in quotes)}。" if quotes else ""
    head = "；".join(after.split("。", 1)[0].split("；")[:2]) if after else ""
    deleted = next((part.strip() + "。" for part in after.split("。") if "删除了" in part), "")
    fact = old + (head.rstrip("。") + "。" if head else "")
    if deleted and deleted not in fact:
        fact += deleted
    fact = fact or _sentences(_prose(item.get("mechanism") or ""), 1, 220)
    return f"{fact}作者没有说明修改原因，因此不能确定这次调整要解决的具体问题。".strip()


def _paragraphs(graph: dict, item: dict) -> list[str]:
    rows = []
    limitation = item.get("limitation") or ""
    inferred = "推断" in limitation and "未给出原因" in limitation
    if inferred:
        rows.append(_stated_change(item))
    else:
        problem = _useful_problem(limitation)
        if problem:
            rows.append(problem)
    mechanism = "" if inferred else _prose(item.get("mechanism") or "")
    if mechanism:
        text = _sentences(mechanism, 2, 460)
        place = _key_place(item)
        path = (item.get("evidence") or {}).get("path") or ""
        base = path.rsplit("/", 1)[-1]
        if place and base and base not in text:
            text = f"{text} 主要改动在 {place}。"
        rows.append(text)
    elif not inferred:
        hint = _code_hint(item)
        place = _key_place(item) or "这次提交"
        count = len([row for row in _commit_files(graph, item) if isinstance(row, dict) and row.get("path")])
        if hint:
            extra = f"另外 {count - 1} 个文件的 diff 在 JSON。" if count > 1 else ""
            rows.append(f"{place} 里能直接看到的改动是 `{_show_code(hint)}`。{extra}".strip())
        else:
            after = _prose(item.get("after_behavior") or "")
            if after:
                rows.append(_sentences(after, 2, 180))
    impact = _prose(item.get("impact") or "")
    extras = [piece for piece in (
        _sentences(impact, 1, 160) if impact and not impact.startswith("未知") and "测试" not in impact and "assert" not in impact else "",
        _test_sentence(item),
        _local_limit(item),
    ) if piece]
    room = max(0, 4 - len(rows))
    rows.extend(extras[-room:] if room else [])
    return rows


def _analysis_event(graph: dict, index: int, item: dict) -> list[str]:
    rows = [f"### {index}. {_overview_sentence(item)}", ""]
    for paragraph in _paragraphs(graph, item):
        rows.extend([paragraph, ""])
    return rows


def _format_event(index: int, event: dict) -> list[str]:
    title = f"{event.get('kind', '变更')} · {event.get('area', '模块')}"
    rows = [f"### {index}. {title}", ""]
    for key in ("before", "after", "impact"):
        text = " ".join((event.get(key) or "").split())
        if text:
            rows.extend([_sentences(text, 2, 180), ""])
    fact = " ".join((event.get("test_fact") or "").split())
    if fact:
        rows.extend([_sentences(fact, 1, 160), ""])
    return rows


def _commit_story(repo: str, commit: str) -> str | None:
    try:
        info = get_commit_info(repo, commit)
    except GitError:
        return None
    subject = _plain_subject(info.get("subject") or "")
    if not subject:
        return None
    return f"提交说明：{subject}（`{info['commit_id'][:12]}`）。提交说明不是原因。"


def _specified_commit(graph: dict, repo: str, commit: str) -> list[str]:
    short = commit[:12]
    shown = any(
        (cid := ((item.get("evidence") or {}).get("commit_id") or "")).startswith(short) or short.startswith(cid[:12])
        for item in graph.get("event_analyses") or []
    )
    if shown:
        return []
    note = _commit_story(repo, commit) or "提交说明没有读到。"
    return ["", f"指定提交 `{short}` 不在上面的变更里。{note} 文件和 diff 在 JSON。"]


def build_evolution_document(repo_info: dict, graph: dict) -> dict:
    deep = graph.get("deep_events") or build_deep_events(graph)
    return {
        "repository": repo_info,
        "evolution_window": graph.get("evolution_window"),
        "chore_commit_ids": graph.get("chore_commit_ids") or [],
        "deep_events": deep,
        "design_changes": graph.get("design_changes") or [],
        "history_events": graph.get("history_events") or [],
        "change_events": graph.get("change_events") or [],
        "event_analyses": graph.get("event_analyses") or [],
        "theme_rows": graph.get("theme_rows") or [],
        "evolution_analysis": graph.get("evolution_analysis"),
        "unknowns": ["变更动机", "缺陷是否在线上成立", "未纳入窗口的历史", "模型串联解读中的推断"],
    }