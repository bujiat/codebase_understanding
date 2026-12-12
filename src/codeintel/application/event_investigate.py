"""用已有的研究循环补 EventAnalysis。主题只接受模型引用过的交叉证据。"""

from __future__ import annotations

import json
import re

from codeintel.agent.research import research_execution
from codeintel.observe.trace import note_use, stage
from codeintel.application.change_event import theme_candidates
from codeintel.model_config import model_is_set

_VERSIONED = ["read_file_at_commit", "read_symbol_at_commit", "compare_file", "commit_patch", "commit_files"]

_EVENT_QUESTION = """解释这一次提交。材料里的 steps 是当前版本，不能当成当时的结构。
先看 files 里有哪些路径，再决定读哪些历史代码。用 read_file_at_commit、read_symbol_at_commit、compare_file 或 commit_patch，commit 用材料里的 commit 和 parent。不要读工作区代替历史版本。
没有符号索引时只根据 diff 和读到的片段说，并在 unknowns 写明粒度。
只输出一个 JSON，键为 feature、before_behavior、limitation、after_behavior、mechanism、impact、lessons、current_state、unknowns。
before_behavior 写父版本里相关代码当时怎么工作。limitation 只写有证据的局限，并区分作者说明和推断。mechanism 写多个文件如何一起改，不要只罗列函数名。after_behavior 写目标提交里现在怎么工作，以及什么没变。impact 没有调用或数据流证据就写「未知」。lessons 写测试实际验证的行为；没有测试就写没有相关测试。current_state 写和当前工作区是否还一致；没有读到当前版本就写「未知」。
没有材料就写「未知」。unknowns 必须包含「设计动机」。提交说明只是线索，不能写成原因。"""

_THEME_QUESTION = """判断这些候选能否收成同一主题。相同步骤不能单独确认。
只有 because 原样包含 evidence 里的名字，confirmed 才能为 true。
只输出 {"decisions":[{"commits":["12位","12位"],"confirmed":false,"because":""}]}"""


def investigate_events(repo_path: str, events: list[dict], analyses: list[dict], graph: dict | None = None, complete_fn=None) -> list[dict]:
    if complete_fn is None and not model_is_set():
        return analyses
    background = _background(graph)
    return [
        _investigate_one(repo_path, event, analysis, background, complete_fn)
        for event, analysis in zip(events, analyses)
    ]


def judge_themes(repo_path: str, events: list[dict], complete_fn=None) -> list[dict]:
    candidates = theme_candidates(events)
    with stage("themes") as step:
        if not candidates or (complete_fn is None and not model_is_set()):
            step["output"] = "skipped"
            return candidates
        return _judge_themes(repo_path, candidates, complete_fn)


def _judge_themes(repo_path: str, candidates: list[dict], complete_fn) -> list[dict]:
    found = research_execution(
        repo_path,
        json.dumps(candidates, ensure_ascii=False),
        question=_THEME_QUESTION,
        complete_fn=complete_fn,
        max_turns=4,
        max_tool_calls=2,
        max_seconds=40,
        max_chars=12000,
        tool_names=_VERSIONED,
    )
    parsed = _object(found.get("text") or "")
    decisions = (parsed or {}).get("decisions") if isinstance(parsed, dict) else None
    if not isinstance(decisions, list):
        decisions = []
    note_use(
        name="themes",
        kept=isinstance(parsed, dict),
        reason="" if isinstance(parsed, dict) else (found.get("text") or "主题结论没有采用"),
        used_text=(found.get("text") or "") if isinstance(parsed, dict) else "",
    )
    judged = []
    for item in candidates:
        row = dict(item)
        row["confirmed"] = False
        for decision in decisions:
            if not isinstance(decision, dict):
                continue
            commits = decision.get("commits") or []
            if set(commits) != set(item["commits"]):
                continue
            because = str(decision.get("because") or "")
            evidence = item.get("evidence") or []
            if decision.get("confirmed") and evidence and any(name in because for name in evidence):
                row["confirmed"] = True
                row["reason"] = because
        if found.get("incomplete"):
            row["incomplete"] = True
        judged.append(row)
    return judged


def _investigate_one(repo_path: str, event: dict, analysis: dict, background: dict, complete_fn) -> dict:
    prepared = dict(analysis)
    prepared.setdefault("commit_id", event.get("commit_id") or "")
    prepared.setdefault("parent", event.get("parent") or "")
    task = json.dumps(_event_task(event, prepared, background), ensure_ascii=False)
    with stage("event", input_summary=(event.get("commit_id") or "")[:12]):
        return _finish_event(repo_path, task, prepared, complete_fn)


def _event_task(event: dict, analysis: dict, background: dict) -> dict:
    files = [item for item in (event.get("files") or []) if isinstance(item, dict)]
    shown = []
    for item in files[:8]:
        shown.append(
            {
                "path": item.get("path") or "",
                "old_path": item.get("old_path") or "",
                "status": item.get("status") or "",
                "role": item.get("role") or "",
                "language": item.get("language") or "",
                "symbol": item.get("symbol") or "",
                "symbols": item.get("symbols") or [],
                "hunk_count": item.get("hunk_count") or 0,
                "changed_ranges": item.get("changed_ranges") or [],
                "patch_truncated": bool(item.get("patch_truncated")),
                "patch_excerpt": "\n".join((item.get("patch_excerpt") or "").splitlines()[:24]),
            }
        )
    return {
        "commit": event.get("commit_id") or "",
        "parent": event.get("parent") or "",
        "subject_clue": event.get("subject") or "",
        "files": shown,
        "other_paths": [item.get("path") or "" for item in files[8:]],
        "relations": event.get("relations") or [],
        "tests": event.get("tests") or [],
        "config": event.get("config") or [],
        "docs": event.get("docs") or [],
        "unrecognized": event.get("unrecognized") or [],
        "current_head_note": (event.get("system_slice") or {}).get("note") or "",
        "rule_unknowns": analysis.get("unknowns") or [],
        "project_now": background,
    }


def _finish_event(repo_path: str, task: str, analysis: dict, complete_fn) -> dict:
    found = research_execution(
        repo_path,
        task,
        question=_EVENT_QUESTION,
        complete_fn=complete_fn,
        max_turns=6,
        max_tool_calls=6,
        max_seconds=70,
        max_chars=32000,
        tool_names=_VERSIONED,
    )
    base = dict(analysis)
    prior_lessons = base.get("lessons")
    text = found.get("text") or ""
    parsed = _object(text) if found.get("ok") and not found.get("incomplete") else None
    mechanism = parsed.get("mechanism") if isinstance(parsed, dict) else ""
    trace = _trace(found)
    if not isinstance(parsed, dict) or not isinstance(mechanism, str) or not mechanism.strip():
        return _reject(base, trace, "模型没有给出可解析的机制说明")
    gap = _history_gap(base, found.get("tool_trace") or [])
    if gap:
        return _reject(base, trace, gap)
    for key in ("feature", "before_behavior", "limitation", "after_behavior", "mechanism", "impact", "tradeoff", "lessons", "current_state"):
        value = parsed.get(key)
        if key == "lessons" and "assert" in str(prior_lessons) and "assert" not in str(value or ""):
            extra = value.strip() if isinstance(value, str) else ""
            base[key] = _clip((extra + " " + prior_lessons).strip() if extra and extra != "未知" else prior_lessons)
            continue
        if isinstance(value, str) and value.strip():
            base[key] = _clip(value)
    unknowns = parsed.get("unknowns")
    if isinstance(unknowns, list) and all(isinstance(item, str) and item.strip() for item in unknowns):
        base["unknowns"] = unknowns
    outside = _outside_paths(text, base)
    if outside:
        base.setdefault("unknowns", [])
        if "模型提到了本次提交之外的路径" not in base["unknowns"]:
            base["unknowns"].append("模型提到了本次提交之外的路径")
    base["source"] = "model"
    base["incomplete"] = False
    base["investigation"] = {
        "commit": base.get("commit_id") or "",
        "parent": base.get("parent") or "",
        "kept": True,
        "reason": "",
        "tools": trace,
    }
    note_use(name="event", kept=True, reason="", used_text=mechanism.strip())
    return base


def _reject(base: dict, trace: list[dict], reason: str) -> dict:
    unknowns = list(base.get("unknowns") or [])
    for note in ("调查不完整", reason):
        if note not in unknowns:
            unknowns.append(note)
    base["unknowns"] = unknowns
    base["incomplete"] = True
    base["investigation"] = {
        "commit": base.get("commit_id") or "",
        "parent": base.get("parent") or "",
        "kept": False,
        "reason": reason,
        "tools": trace,
    }
    note_use(name="event", kept=False, reason=reason, used_text="")
    return base


def _same_commit(record: str, expected: str) -> bool:
    left = (record or "").strip().lower()
    right = (expected or "").strip().lower()
    if len(left) < 7 or len(right) < 7:
        return False
    return left.startswith(right) or right.startswith(left)


def _history_gap(analysis: dict, tool_trace: list) -> str:
    """有父提交时，父版本和目标版本都要有成功的源码读取。diff 不算。"""
    parent = analysis.get("parent") or ""
    commit = analysis.get("commit_id") or ""
    saw_parent = False
    saw_commit = False
    for item in tool_trace:
        if not isinstance(item, dict) or item.get("status") not in (None, "", "ok"):
            continue
        for read in item.get("reads") or []:
            if not isinstance(read, dict) or read.get("kind") != "source":
                continue
            recorded = str(read.get("commit") or "")
            if parent and _same_commit(recorded, parent):
                saw_parent = True
            if _same_commit(recorded, commit):
                saw_commit = True
    if not parent:
        if not saw_commit:
            return "缺少目标提交源码读取"
        return "根提交没有父版本，不能做变更前后比较"
    missing = []
    if not saw_parent:
        missing.append("父提交源码")
    if not saw_commit:
        missing.append("目标提交源码")
    if missing:
        return "缺少" + "、".join(missing) + "读取"
    return ""


def _trace(found: dict) -> list[dict]:
    rows = []
    for item in found.get("tool_trace") or []:
        if not isinstance(item, dict):
            continue
        row = {"name": item.get("name") or "", "arguments": item.get("arguments") or {}}
        if item.get("status"):
            row["status"] = item["status"]
        if item.get("error"):
            row["error"] = str(item["error"])[:200]
        if item.get("reads"):
            row["reads"] = item["reads"]
        rows.append(row)
        if len(rows) >= 12:
            break
    return rows


def _outside_paths(text: str, analysis: dict) -> list[str]:
    known = set()
    evidence = analysis.get("evidence") or {}
    if evidence.get("path"):
        known.add(str(evidence["path"]).replace("\\", "/"))
    for item in evidence.get("files") or []:
        if isinstance(item, dict) and item.get("path"):
            known.add(str(item["path"]).replace("\\", "/"))
    found = []
    for match in re.findall(r"[\w./\\-]+\.(?:py|go|js|ts|tsx|java|rb|rs|md|yml|yaml|json|toml)\b", text):
        path = match.replace("\\", "/")
        if path not in known and not any(item.endswith("/" + path) or path.endswith("/" + item) for item in known):
            found.append(path)
    return found[:4]


def _background(graph: dict | None) -> dict:
    if not graph:
        return {}
    steps = []
    for step in graph.get("execution_flow") or []:
        if not isinstance(step, dict):
            continue
        name = step.get("name") or ""
        if name:
            steps.append({"name": name, "text": (step.get("text") or "")[:240]})
        if len(steps) >= 6:
            break
    return {
        "command": graph.get("primary_command"),
        "parts": [{"name": item.get("name"), "role": item.get("text") or ""} for item in graph.get("parts") or []],
        "steps": steps,
    }


def _object(text: str) -> dict | None:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _clip(value: str, limit: int = 1600) -> str:
    compact = " ".join(value.split())
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "…"
