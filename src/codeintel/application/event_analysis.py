"""EventAnalysis 与 ChangeEvent 分开。这里的句子只转述已采集的 diff 和执行流位置。"""

from __future__ import annotations


def explain_event(item: dict) -> str:
    """用执行流步骤和 diff 原文写成一段话。模型结论另走一段，没有步骤时不推测循环行为。"""
    if item.get("source") == "model":
        unknowns = "、".join(item.get("unknowns") or []) or "无"
        incomplete = "调查不完整。" if item.get("incomplete") else ""
        return (
            f"{item.get('mechanism') or ''} 影响：{item.get('impact') or '未知'}。"
            f"经验：{item.get('lessons') or '未知'}。未知：{unknowns}。{incomplete}"
        )
    step = item.get("step") or ""
    added = "；".join(item.get("added_lines") or []) or "无"
    removed = "；".join(item.get("removed_lines") or []) or "无"
    if not step:
        return (
            f"这次没有对上当前执行流。文本从「{removed}」改为「{added}」。"
            "不能据此判断项目主流程变了。"
        )
    lesson = item.get("lessons") or "未知"
    return (
        f"该改动映射到步骤 `{step}`。父版本此处是「{removed}」，该提交改为「{added}」。"
        f"{item.get('impact') or ''} 测试方面：{lesson}。设计动机未知。"
    )


def explain_theme(rows: list[dict], analyses: list[dict]) -> list[str]:
    confirmed = [item for item in rows if item.get("confirmed")]
    if not confirmed:
        pending = [item for item in rows if item.get("evidence")]
        if not pending:
            return ["这些事件没有足够的交叉证据，保持独立。"]
        bits = []
        for item in pending:
            marks = "、".join(f"`{name}`" for name in item.get("evidence") or [])
            commits = "、".join(f"`{commit}`" for commit in item["commits"])
            bits.append(f"{commits} 都碰到 {marks}")
        return ["；".join(bits) + "。这只是候选，没有确认成同一主题，所以保持独立。"]
    by_commit = {(item.get("commit_id") or "")[:12]: item.get("step") or "未映射" for item in analyses}
    lines = []
    linked = set()
    for item in confirmed:
        names = "、".join(f"`{commit}` 的 `{by_commit.get(commit, '未知')}`" for commit in item["commits"])
        marks = "、".join(f"`{name}`" for name in item.get("evidence") or [])
        lines.append(f"{names} 通过 {marks} 发生联系：一边的 diff 里出现这些名字，另一边所在步骤的流程说明也提到它们。这只说明两条路径都碰到该名字，不能写成同一次设计。")
        linked.update(item["commits"])
    outsiders = [commit for commit in by_commit if commit not in linked]
    if outsiders:
        lines.append("其余提交没有这种交叉，保持独立：" + "、".join(f"`{commit}`" for commit in outsiders) + "。")
    return lines


def analyze_change_events(events: list[dict]) -> list[dict]:
    return [analyze_change_event(event) for event in events]


def analyze_change_event(event: dict) -> dict:
    files = [item for item in (event.get("files") or []) if isinstance(item, dict)]
    primary = _primary_file(event)
    removed = _diff_lines(primary.get("patch_excerpt") or "", "-")
    added = _diff_lines(primary.get("patch_excerpt") or "", "+")
    step = primary.get("flow_step") or ""
    sentences = [_file_sentence(item) for item in files]
    mechanism = " ".join(sentence for sentence in sentences if sentence) or "未知"
    if len(mechanism) > 900:
        mechanism = mechanism[:900] + "…"
    unknowns = ["设计动机"]
    if any(item.get("role") == "unrecognized" for item in files):
        unknowns.append("有文件未能识别语言或结构")
    if any(item.get("patch_truncated") for item in files):
        unknowns.append("部分 diff 已截断，未读入的后半段不能当已分析")
    if any(item.get("language") and item.get("language") != "python" and not item.get("symbol") for item in files):
        unknowns.append("没有符号索引的语言只做到文件和 diff")
    if any(item.get("binary") for item in files):
        unknowns.append("二进制文件没有文本行为")
    parent = event.get("parent") or ""
    evidence = {
        "commit_id": (event.get("commit_id") or "")[:12],
        "path": primary.get("path") or "",
        "symbol": primary.get("symbol") or "",
        "grain": primary.get("mapping_grain") or "none",
        "uncertainty": primary.get("mapping_uncertainty") or "unknown",
        "files": [
            {
                "path": item.get("path") or "",
                "status": item.get("status") or "",
                "role": item.get("role") or "",
                "symbol": item.get("symbol") or "",
                "symbols": item.get("symbols") or [],
                "hunk_count": item.get("hunk_count") or 0,
            }
            for item in files
        ],
    }
    return {
        "commit_id": event.get("commit_id"),
        "before_state": _state("父版本", removed, ""),
        "after_state": _state("该提交", added, ""),
        "mechanism": mechanism,
        "impact": _impact(event, files),
        "step": step,
        "added_lines": added[:6],
        "removed_lines": removed[:6],
        "tradeoff": "未知",
        "lessons": _assert_lines(event)
        or ("这次提交包含测试文件，但没有读到具体断言。" if event.get("tests") else "这次提交没有识别到测试变更。"),
        "unknowns": unknowns,
        "evidence": evidence,
        "parent": parent[:12],
        "feature": _feature(files),
        "before_behavior": "改前摘录：" + ("；".join(removed[:3]) or "未知"),
        "limitation": _limitation(event),
        "after_behavior": "改后摘录：" + ("；".join(added[:3]) or "未知"),
    }


def mark_still_present(repo: str, head: str, analyses: list[dict]) -> None:
    """对照当前版本的符号正文。一段新增文字还在，不能当成功能仍然有效。"""
    from codeintel.repository.git_client import GitError, get_file_at_commit, read_symbol_at_commit

    for item in analyses:
        evidence = item.get("evidence") or {}
        path = evidence.get("path") or ""
        symbol = evidence.get("symbol") or ""
        commit = item.get("commit_id") or ""
        names = [symbol] if symbol else []
        for row in evidence.get("files") or []:
            if row.get("path") != path:
                continue
            for name in row.get("symbols") or []:
                if name and name not in names:
                    names.append(name)
        relation = "unknown"
        try:
            if names and path and commit:
                states = []
                for name in names[:6]:
                    then = read_symbol_at_commit(repo, commit, path, name)
                    now = read_symbol_at_commit(repo, head, path, name)
                    if then.get("found") and now.get("found"):
                        same = (then.get("text") or "").strip() == (now.get("text") or "").strip()
                        states.append("same" if same else "changed")
                    elif then.get("found"):
                        states.append("missing")
                if "changed" in states:
                    relation = "changed"
                elif "missing" in states and "same" not in states:
                    relation = "missing"
                elif states and all(state == "same" for state in states):
                    relation = "same"
            elif path:
                needle = ((item.get("added_lines") or [""])[0] or "")[:80]
                try:
                    text = get_file_at_commit(repo, path, head)["content"]
                except GitError:
                    relation = "missing"
                else:
                    relation = "text_only" if needle and needle in text else "unknown"
        except GitError:
            relation = "unknown"
        item["head_relation"] = relation
        if relation == "same":
            item["still_in_head"] = True
        elif relation in {"changed", "missing"}:
            item["still_in_head"] = False
        else:
            item["still_in_head"] = None


def _primary_file(event: dict) -> dict:
    files = event.get("files") or []
    ranked = sorted(
        files,
        key=lambda item: (
            0 if item.get("flow_step") and item.get("role") == "implementation" else 1,
            0 if item.get("role") == "implementation" else 1,
            0 if item.get("role") == "config" else 1,
        ),
    )
    return ranked[0] if ranked else {}


def _diff_lines(patch: str, mark: str) -> list[str]:
    rows = []
    per_hunk = 0
    for line in patch.splitlines():
        if line.startswith("@@"):
            per_hunk = 0
            continue
        if not line.startswith(mark) or line.startswith(mark * 2):
            continue
        if per_hunk >= 2:
            continue
        text = line[1:].strip()
        if not text:
            continue
        per_hunk += 1
        rows.append(text[:180])
        if len(rows) >= 8:
            break
    return rows


def _file_sentence(item: dict) -> str:
    path = item.get("path") or "未知路径"
    status = item.get("status") or "unknown"
    role = item.get("role") or "unrecognized"
    if item.get("binary") or role == "binary":
        return f"`{path}` 是二进制文件，状态 {status}，没有文本 diff。"
    if role == "unrecognized":
        return f"`{path}` 未能识别语言或结构，状态 {status}，仍保留在这次提交里。"
    symbol = item.get("symbol") or path
    others = [name for name in (item.get("symbols") or []) if name and name != symbol]
    removed = _diff_lines(item.get("patch_excerpt") or "", "-")
    added = _diff_lines(item.get("patch_excerpt") or "", "+")
    quoted = ""
    if removed or added:
        quoted = f"删除「{'；'.join(removed[:2]) or '无'}」，新增「{'；'.join(added[:2]) or '无'}」。"
    change = (f"还碰到 {'、'.join(others[:4])}。" if others else "") + quoted
    hunks = item.get("hunk_count") or 0
    span = f"共 {hunks} 处。" if hunks else ""
    truncated = "diff 已截断。" if item.get("patch_truncated") else ""
    old = f"重命名自 `{item['old_path']}`。" if status == "renamed" and item.get("old_path") else ""
    grain = item.get("mapping_grain") or "none"
    return f"`{symbol}`（{path}，{status}，{role}，粒度 {grain}）。{old}{span}{change}{truncated}"


def _feature(files: list[dict]) -> str:
    names = []
    for item in files:
        label = item.get("symbol") or item.get("path") or ""
        if label and label not in names:
            names.append(label)
        if len(names) >= 4:
            break
    if not names:
        return "未知"
    if len(files) > 1:
        return "同一次提交中的 " + "、".join(names)
    return names[0]


def _limitation(event: dict) -> str:
    if not (event.get("parent") or ""):
        return "这是根提交，没有父版本，不能说明变更前的行为。提交说明也不能当成原因。"
    if _author_issue(event):
        return "提交说明里提到了问题线索，仍不能直接当成根因。"
    return "提交说明只是线索。没有问题描述、工单或测试能单独证明改前的局限。"


def _author_issue(event: dict) -> bool:
    subject = (event.get("subject") or "").lower().replace(":", " ").replace("-", " ")
    tokens = set(subject.split())
    return bool({"fix", "bug", "issue"} & tokens) or "#" in (event.get("subject") or "")


def _impact(event: dict, files: list[dict]) -> str:
    bits = []
    for item in files:
        path = item.get("path") or ""
        if not path:
            continue
        bits.append(f"`{path}`（{item.get('role') or 'unrecognized'}）")
    test_paths = event.get("tests") or []
    tests = "、".join(f"`{path}`" for path in test_paths[:6])
    if len(test_paths) > 6:
        tests += f" 等 {len(test_paths)} 个"
    links = event.get("relations") or []
    link_text = ""
    if links:
        shown = "、".join(f"`{item.get('from')}` 与 `{item.get('to')}`" for item in links[:3])
        link_text = f"同一提交里这些文件的 diff 互相出现了对方的名字：{shown}。"
    shown = bits[:8]
    rest = len(bits) - len(shown)
    body = "这次提交包含 " + "、".join(shown) + "。" if shown else "未知。"
    if rest > 0:
        body += f"其余 {rest} 个文件见 JSON。"
    if tests:
        body += f"其中测试文件是 {tests}。"
    body += link_text
    body += "没有调用方或数据流证据时，不推测影响范围。"
    return body


def _state(label: str, lines: list[str], excerpt: str) -> str:
    if lines:
        return f"{label}中与改动直接相关的代码：{'；'.join(lines)}"
    if label == "父版本":
        return "这次 diff 没有删除行。父版本在新增语句的位置没有对应旧代码。"
    snippet = " ".join(excerpt.splitlines()[:4])[:240]
    if snippet:
        return f"{label}文件摘录：{snippet}"
    return "未知"


def _assert_lines(event: dict) -> str:
    lines = []
    for item in event.get("files") or []:
        if item.get("role") != "test":
            continue
        lines.extend(item.get("added_asserts") or [])
        if len(lines) >= 2:
            break
    lines = lines[:2]
    if not lines:
        return ""
    return "测试新增的检查：" + "；".join(lines)
