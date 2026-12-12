"""用规则核对一次运行记录。不把模型原文当作标准答案。"""

import difflib
import json
import re
from pathlib import Path

_CITATION = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:py|md|toml)):(\d+)")
_CHECK_NAMES = (
    "prompt_version",
    "model_recorded",
    "usage_source",
    "context_has_task",
    "evidence_coverage",
    "evidence_in_context",
    "factual_truth",
)


def _load(directory: Path) -> tuple[dict, list[dict]]:
    run_path = directory / "run.json"
    trace_path = directory / "trace.jsonl"
    if not run_path.is_file() or not trace_path.is_file():
        raise ValueError(f"运行记录不完整：{directory}")
    run = json.loads(run_path.read_text(encoding="utf-8"))
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return run, events


def _calls(events: list[dict]) -> list[dict]:
    return [item for item in events if item.get("type") == "llm_call"]


def _stored_text(value) -> str | None:
    return value if isinstance(value, str) else None


def _citations(text: str) -> list[str]:
    found = []
    seen: set[str] = set()
    for match in _CITATION.finditer(text):
        path = match.group(1).replace("\\", "/")
        point = f"{path}:{match.group(2)}"
        if point not in seen:
            seen.add(point)
            found.append(point)
    return found


def _context_text(events: list[dict], agent_id: str) -> str | None:
    """返回这个研究循环当时能看见的文字。摘要或关闭正文时无法核对，返回 None。"""
    pieces: list[str] = []
    for item in events:
        if agent_id and item.get("agent_run_id") != agent_id:
            continue
        if item.get("type") == "llm_call":
            if item.get("content_mode") != "full":
                return None
            for message in item.get("messages_sent") or []:
                if not isinstance(message, dict) or message.get("role") == "assistant":
                    continue
                text = _stored_text(message.get("content"))
                if text is None:
                    return None
                pieces.append(text)
        elif item.get("type") == "tool_call":
            if item.get("content_mode") != "full":
                return None
            text = _stored_text(item.get("result_text"))
            if text is None:
                return None
            pieces.append(text)
    return "\n".join(pieces)


def _kept_texts(events: list[dict]) -> list[tuple[str, str | None]]:
    kept = []
    for item in events:
        if item.get("type") != "use" or not item.get("kept"):
            continue
        kept.append((str(item.get("agent_run_id") or ""), _stored_text(item.get("used_text"))))
    return kept


def _check(name: str, status: str, **detail) -> dict:
    return {"name": name, "status": status, **detail}


def evaluate_trace(directory: Path, case: str) -> dict:
    """读 run.json 和 trace.jsonl，给出规则结论。事实对错标 unavailable。"""
    run, events = _load(directory)
    calls = _calls(events)
    versions = []
    for call in calls:
        version = str(call.get("prompt_version") or "")
        if version and version not in versions:
            versions.append(version)
    models = [
        {
            "requested_model": call.get("requested_model") or "",
            "response_model": call.get("response_model") or "",
            "provider": call.get("provider") or "",
        }
        for call in calls
    ]
    checks = [
        _prompt_check(calls, versions),
        _model_check(models),
        _usage_check(calls),
        _task_check(events),
        *_evidence_checks(events),
        _check("factual_truth", "unavailable", detail="规则不能判断句子是否为真"),
    ]
    by_name = {item["name"]: item for item in checks}
    ordered = [by_name[name] for name in _CHECK_NAMES]
    return {
        "case": case,
        "run_id": run.get("run_id") or "",
        "prompt_version": versions[0] if len(versions) == 1 else "",
        "prompt_versions": versions,
        "model": models[0]["requested_model"] if models else "",
        "provider": models[0]["provider"] if models else "",
        "response_model": models[0]["response_model"] if models else "",
        "checks": ordered,
    }


def _prompt_check(calls: list[dict], versions: list[str]) -> dict:
    if not calls or any(not call.get("prompt_version") for call in calls):
        return _check("prompt_version", "fail", version="", detail="有的模型调用没有提示词版本")
    version = versions[0] if len(versions) == 1 else ""
    return _check("prompt_version", "pass", version=version, versions=versions)


def _model_check(models: list[dict]) -> dict:
    if not models:
        return _check("model_recorded", "fail", detail="没有模型调用")
    missing = [item for item in models if not (item["requested_model"] or item["response_model"] or item["provider"])]
    if missing:
        return _check("model_recorded", "fail", detail="有的调用没有模型或提供者")
    return _check("model_recorded", "pass", models=models)


def _usage_check(calls: list[dict]) -> dict:
    allowed = {"provider", "unavailable"}
    if not calls:
        return _check("usage_source", "fail", detail="没有模型调用")
    for call in calls:
        if call.get("usage_source") not in allowed or call.get("cost_source") not in allowed:
            return _check("usage_source", "fail", detail="用量来源不是 provider 或 unavailable")
        if call.get("chars_source") == "provider":
            return _check("usage_source", "fail", detail="字符数被写成了服务商用量")
    return _check("usage_source", "pass")


def _task_check(events: list[dict]) -> dict:
    for call in _calls(events):
        if call.get("content_mode") != "full":
            return _check("context_has_task", "unavailable", detail="没有保存完整上下文")
        messages = call.get("messages_sent") or []
        user = "\n".join(
            message.get("content")
            for message in messages
            if isinstance(message, dict) and message.get("role") == "user" and isinstance(message.get("content"), str)
        )
        if "<task>" not in user or not user.strip():
            return _check("context_has_task", "fail", detail="发给模型的用户消息里没有任务")
    if not _calls(events):
        return _check("context_has_task", "fail", detail="没有模型调用")
    return _check("context_has_task", "pass")


def _evidence_checks(events: list[dict]) -> list[dict]:
    kept = _kept_texts(events)
    if not kept:
        return [
            _check("evidence_coverage", "unavailable", detail="没有采用的结论"),
            _check("evidence_in_context", "unavailable", detail="没有采用的结论"),
        ]
    if any(text is None for _agent, text in kept):
        return [
            _check("evidence_coverage", "unavailable", detail="结论正文没有完整保存"),
            _check("evidence_in_context", "unavailable", detail="结论正文没有完整保存"),
        ]
    missing_citation = [
        text for _agent, text in kept if text is not None and not _citations(text) and "结论：未知" not in text
    ]
    coverage = _check("evidence_coverage", "pass")
    if missing_citation:
        coverage = _check("evidence_coverage", "fail", detail="采用的结论没有路径行号，也没有写未知")
    missing_points: list[str] = []
    for agent_id, text in kept:
        if text is None:
            continue
        points = _citations(text)
        if not points:
            continue
        context = _context_text(events, agent_id)
        if context is None:
            return [
                coverage,
                _check("evidence_in_context", "unavailable", detail="上下文没有完整保存"),
            ]
        missing_points.extend(point for point in points if point not in context)
    if missing_points:
        return [
            coverage,
            _check("evidence_in_context", "fail", missing=missing_points[:8]),
        ]
    if not any(_citations(text or "") for _agent, text in kept):
        return [coverage, _check("evidence_in_context", "unavailable", detail="没有路径行号可核对")]
    return [coverage, _check("evidence_in_context", "pass")]


def compare_baseline(evaluation: dict, baseline: dict) -> str:
    """只比较案例名、检查项和提示词版本。相同则返回空字符串。"""
    left = _comparable(evaluation)
    right = _comparable(baseline)
    if left == right:
        return ""
    return "\n".join(
        difflib.unified_diff(
            json.dumps(right, ensure_ascii=False, indent=2).splitlines(),
            json.dumps(left, ensure_ascii=False, indent=2).splitlines(),
            fromfile="baseline",
            tofile="actual",
            lineterm="",
        )
    )


def _comparable(document: dict) -> dict:
    checks = []
    for item in document.get("checks") or []:
        row = {"name": item.get("name"), "status": item.get("status")}
        if item.get("name") == "prompt_version":
            row["version"] = item.get("version") or ""
        checks.append(row)
    return {"case": document.get("case") or "", "checks": checks}


def write_evaluation(directory: Path, case: str) -> dict:
    """把评估写进该次运行目录。写失败时抛出，不改已经完成的分析报告。"""
    result = evaluate_trace(directory, case)
    target = directory / "evaluation.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    run_path = directory / "run.json"
    try:
        run = json.loads(run_path.read_text(encoding="utf-8"))
        run["evaluation"] = "evaluation.json"
        run_path.write_text(json.dumps(run, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        return result
    return result
