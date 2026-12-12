"""一次命令的运行记录。写失败不影响分析。费用算不出就标 unavailable。"""

import hashlib
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

_BEARER = re.compile(r"Bearer\s+\S+", re.I)
_SK = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")
_SENSITIVE = {"api_key", "authorization", "secret", "password", "access_token", "refresh_token"}

_current = None
_open_agent: dict = {}
_last_agent: dict = {}
_http: dict = {}
_sent: list = []


class _Run:
    def __init__(self, run_id: str, directory: Path, command: str, repository: str) -> None:
        self.run_id = run_id
        self.directory = directory
        self.command = command
        self.repository = repository
        self.started_at = _now()
        self.finished_at = ""
        self.status = "running"
        self.final_output = ""
        self.error = ""
        self.stages: list[str] = []
        self.seq = 0
        self.configuration = _configuration()

    def next_id(self, kind: str) -> str:
        self.seq += 1
        return f"{kind}-{self.seq}"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sensitive(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SENSITIVE or lowered.endswith("api_key") or "password" in lowered


def _configured_secrets() -> list[str]:
    found = []
    try:
        from codeintel.model_config import chosen_model

        key = chosen_model().get("api_key") or ""
    except Exception:
        key = ""
    if len(key) >= 8:
        found.append(key)
    return found


def redact(value, secret: str = ""):
    """去掉密钥。普通源码原文保留。"""
    if isinstance(value, str):
        text = _BEARER.sub("Bearer [redacted]", value)
        text = _SK.sub("[redacted]", text)
        secrets = [secret] if secret and len(secret) >= 8 else []
        for item in _configured_secrets():
            if item not in secrets:
                secrets.append(item)
        for item in secrets:
            if item in text:
                text = text.replace(item, "[redacted]")
        return text
    if isinstance(value, dict):
        return {key: "[redacted]" if _sensitive(str(key)) else redact(item, secret) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secret) for item in value]
    return value


def _configuration() -> dict:
    try:
        from codeintel.model_config import chosen_model

        chosen = chosen_model()
    except Exception:
        return {}
    base = chosen.get("base_url") or ""
    return {
        "model": chosen.get("name") or "",
        "provider": urlparse(base).netloc if base else "",
        "content": content_mode(),
    }


def _enabled() -> bool:
    return os.environ.get("CODEINTEL_TRACE", "on").strip().lower() not in {"0", "off", "false", "no"}


def content_mode() -> str:
    """full 保存原文，summary 只留前 500 字，off 只留哈希。未识别的值按 summary。"""
    value = os.environ.get("CODEINTEL_TRACE_CONTENT", "summary").strip().lower()
    if value in {"full", "summary", "off"}:
        return value
    return "summary"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def prompt_version(messages: list) -> str:
    """实际发出的系统提示的哈希。没有系统提示时为空。"""
    for item in messages or []:
        if isinstance(item, dict) and item.get("role") == "system":
            return _digest(_as_text(item.get("content")))
    return ""


def _as_text(value) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, default=str)


def present_text(text: str):
    """按记录级别收起一段文字。哈希始终按全文计算。"""
    mode = content_mode()
    if mode == "full":
        return text
    body = {"chars": len(text), "sha256": _digest(text)}
    if mode == "summary":
        body["preview"] = text[:500]
    return body


def _fingerprint(message: dict) -> dict:
    text = _as_text(message.get("content"))
    item = {"role": str(message.get("role") or ""), "chars": len(text), "sha256": _digest(text)}
    mode = content_mode()
    if mode == "full":
        item["content"] = text
    elif mode == "summary":
        item["preview"] = text[:500]
    return item


def diff_messages(previous: list, current: list) -> dict:
    """比较连续两轮实际发送的消息。相同前缀和后缀不算变化。"""
    def items(messages: list) -> list:
        found = []
        for item in messages or []:
            if isinstance(item, dict):
                found.append(_fingerprint(item))
            else:
                found.append(_fingerprint({"role": "", "content": str(item)}))
        return found

    prev = items(previous)
    curr = items(current)
    start = 0
    while start < len(prev) and start < len(curr) and prev[start]["sha256"] == curr[start]["sha256"] and prev[start]["role"] == curr[start]["role"]:
        start += 1
    end_prev = len(prev)
    end_curr = len(curr)
    while (
        end_prev > start
        and end_curr > start
        and prev[end_prev - 1]["sha256"] == curr[end_curr - 1]["sha256"]
        and prev[end_prev - 1]["role"] == curr[end_curr - 1]["role"]
    ):
        end_prev -= 1
        end_curr -= 1
    removed = prev[start:end_prev]
    added = curr[start:end_curr]
    changed: list = []
    if removed and len(removed) == len(added) and all(old["role"] == new["role"] for old, new in zip(removed, added)):
        changed = [{"role": old["role"], "before": old, "after": new} for old, new in zip(removed, added)]
        removed = []
        added = []
    return {"content_mode": content_mode(), "added": added, "removed": removed, "changed": changed}


def reset_context() -> None:
    global _sent
    _sent = []


def note_context(window: list) -> dict:
    """记下这一轮窗口相对上一轮的差异，并记住这一轮。"""
    global _sent
    diff = diff_messages(_sent, window)
    _sent = [dict(item) if isinstance(item, dict) else item for item in window or []]
    return diff


def present_message(message: dict) -> dict:
    if content_mode() == "full" or not isinstance(message, dict):
        return message
    kept = {}
    for key, value in message.items():
        if key == "content":
            kept[key] = present_text(_as_text(value))
        elif key == "tool_calls" and content_mode() == "off" and isinstance(value, list):
            names = []
            for call in value:
                function = (call.get("function") or {}) if isinstance(call, dict) else {}
                names.append(function.get("name") or "")
            kept[key] = names
        else:
            kept[key] = value
    return kept


def present_messages(messages: list) -> list:
    if content_mode() == "full":
        return messages
    return [present_message(item) if isinstance(item, dict) else item for item in messages or []]


def present_response(response):
    if content_mode() == "full" or not isinstance(response, dict):
        return response
    return present_message(response)


def present_arguments(arguments: dict) -> dict:
    if content_mode() != "off" or not isinstance(arguments, dict):
        return arguments
    raw = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
    return {"keys": sorted(str(key) for key in arguments), "sha256": _digest(raw)}


def _tool_body(text: str) -> dict:
    mode = content_mode()
    if mode == "full":
        return {"result_text": text}
    if mode == "summary":
        return {"result_summary": text[:500]}
    return {}


def active_dir() -> Path | None:
    return _current.directory if _current is not None else None


def _stage_id() -> str:
    if _current is None or not _current.stages:
        return ""
    return _current.stages[-1]


def _append(record: dict, run: _Run | None = None) -> None:
    target = run or _current
    if target is None:
        return
    try:
        body = dict(record)
        body.setdefault("run_id", target.run_id)
        line = json.dumps(redact(body), ensure_ascii=False, default=str)
        with (target.directory / "trace.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception:
        return


def _write_run(run: _Run) -> None:
    payload = {
        "run_id": run.run_id,
        "command": run.command,
        "repository": run.repository,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "status": run.status,
        "configuration": run.configuration,
        "final_output": run.final_output,
        "error": run.error,
        "trace": "trace.jsonl",
    }
    try:
        (run.directory / "run.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        return


def start_run(command: str, repository: str, *, root: Path | None = None) -> str:
    """开始一次命令。CODEINTEL_TRACE=off 时不记录。目录建不了就跳过。"""
    global _current, _open_agent, _last_agent
    if _current is not None:
        finish_run("replaced")
    _open_agent = {}
    _last_agent = {}
    _http.clear()
    reset_context()
    if not _enabled():
        return ""
    run_id = uuid.uuid4().hex[:12]
    directory = (root or Path(".runs")) / run_id
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ""
    _current = _Run(run_id, directory, command, repository)
    _write_run(_current)
    return run_id


def finish_run(status: str, *, final_output: str = "", error: str = "") -> str:
    """写完 run.json 并清掉当前记录。没有进行中的记录时什么都不做。"""
    global _current, _open_agent, _last_agent
    run = _current
    if run is None:
        return ""
    run.status = status
    run.final_output = final_output
    run.error = error
    run.finished_at = _now()
    try:
        _write_run(run)
        return str(run.directory)
    except Exception:
        return ""
    finally:
        _current = None
        _open_agent = {}
        _last_agent = {}
        _http.clear()
        reset_context()


def note_http(**fields) -> None:
    """complete_chat 把这一次 HTTP 的结果放在这里，研究循环取走。"""
    _http.clear()
    _http.update(fields)


def take_http() -> dict:
    found = dict(_http)
    _http.clear()
    return found


def usage_fields(usage) -> dict:
    """只采用服务商返回的用量。没有就标 unavailable，不用字符数冒充 token。"""
    empty = {
        "input_tokens": None,
        "output_tokens": None,
        "cached_tokens": None,
        "usage_source": "unavailable",
        "cost": None,
        "cost_source": "unavailable",
    }
    if not isinstance(usage, dict):
        return empty
    has_tokens = any(key in usage for key in ("prompt_tokens", "completion_tokens", "input_tokens", "output_tokens"))
    cost = usage.get("cost") if isinstance(usage.get("cost"), (int, float)) else None
    if not has_tokens and cost is None:
        return empty
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached is None:
        cached = usage.get("prompt_cache_hit_tokens")
    return {
        "input_tokens": usage.get("prompt_tokens", usage.get("input_tokens")),
        "output_tokens": usage.get("completion_tokens", usage.get("output_tokens")),
        "cached_tokens": cached,
        "usage_source": "provider" if has_tokens else "unavailable",
        "cost": cost,
        "cost_source": "provider" if cost is not None else "unavailable",
    }


@contextmanager
def stage(name: str, input_summary: str = ""):
    """记一个阶段。没有进行中的记录时，里面的代码照常执行。"""
    global _last_agent
    box: dict = {"output": ""}
    run = _current
    if run is None:
        yield box
        return
    _last_agent = {}
    stage_id = run.next_id("stage")
    parent = run.stages[-1] if run.stages else ""
    run.stages.append(stage_id)
    started = time.monotonic()
    _append(
        {
            "type": "stage_start",
            "stage_id": stage_id,
            "parent_id": parent,
            "stage_name": name,
            "input_summary": input_summary,
            "started_at": _now(),
        },
        run,
    )
    status = "ok"
    error = ""
    try:
        yield box
    except Exception as exc:
        status = "error"
        error = str(exc)
        raise
    finally:
        if run.stages and run.stages[-1] == stage_id:
            run.stages.pop()
        _append(
            {
                "type": "stage_end",
                "stage_id": stage_id,
                "status": status,
                "output_summary": str(box.get("output") or ""),
                "error": error,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
                "latency_source": "monotonic",
            },
            run,
        )


def begin_agent(task: str) -> str:
    global _open_agent
    if _current is None:
        return ""
    agent_id = _current.next_id("agent")
    _open_agent = {"id": agent_id, "stage_id": _stage_id(), "iteration": 0}
    _append(
        {
            "type": "agent_start",
            "agent_run_id": agent_id,
            "stage_id": _stage_id(),
            "agent_name": "research",
            "task": present_text(task),
            "content_mode": content_mode(),
            "started_at": _now(),
        }
    )
    return agent_id


def bind_iteration(agent_id: str, iteration: int) -> None:
    if _open_agent.get("id") == agent_id:
        _open_agent["iteration"] = iteration


def end_agent(agent_id: str, *, status: str, stop_reason: str, final_result: str) -> None:
    global _open_agent, _last_agent
    if not agent_id or _current is None:
        return
    _append(
        {
            "type": "agent_end",
            "agent_run_id": agent_id,
            "stage_id": _open_agent.get("stage_id") or "",
            "status": status,
            "stop_reason": stop_reason,
            "final_result": present_text(final_result),
            "content_mode": content_mode(),
            "finished_at": _now(),
        }
    )
    _last_agent = dict(_open_agent)
    _open_agent = {}


def record_llm(
    *,
    agent_run_id: str,
    iteration: int,
    messages_sent: list,
    tool_schemas: list,
    response,
    provider: str,
    requested_model: str,
    response_model: str,
    request_parameters: dict,
    usage,
    latency_ms: float,
    status: str,
    error: str,
) -> str:
    if _current is None:
        return ""
    try:
        call_id = _current.next_id("llm")
    except Exception:
        return ""
    counts = usage_fields(usage)
    chars = 0
    for item in messages_sent or []:
        if isinstance(item, dict):
            chars += len(str(item.get("content") or ""))
    _append(
        {
            "type": "llm_call",
            "call_id": call_id,
            "agent_run_id": agent_run_id,
            "stage_id": _stage_id() or (_open_agent.get("stage_id") or ""),
            "iteration": iteration,
            "provider": provider,
            "requested_model": requested_model,
            "response_model": response_model,
            "prompt_version": prompt_version(messages_sent),
            "request_parameters": request_parameters,
            "messages_sent": present_messages(messages_sent),
            "tool_schemas": tool_schemas,
            "content_mode": content_mode(),
            "chars": chars,
            "chars_source": "characters",
            **counts,
            "latency_ms": latency_ms,
            "latency_source": "monotonic",
            "status": status,
            "retry_count": 0,
            "response": present_response(response),
            "error": error,
        }
    )
    return call_id


def record_iteration(
    agent_run_id: str,
    iteration: int,
    llm_call_id: str,
    tool_call_ids: list[str],
    stop_reason: str,
    dropped: int,
    context_diff: dict,
) -> None:
    if _current is None:
        return
    _append(
        {
            "type": "iteration",
            "agent_run_id": agent_run_id,
            "stage_id": _stage_id() or (_open_agent.get("stage_id") or ""),
            "iteration": iteration,
            "llm_call_id": llm_call_id,
            "tool_call_ids": tool_call_ids,
            "dropped": dropped,
            "stop_reason": stop_reason,
            "context_diff": context_diff,
        }
    )


def record_tool(
    name: str,
    arguments: dict,
    text: str,
    status: str,
    error: str,
    latency_ms: float,
) -> str:
    if _current is None:
        return ""
    try:
        tool_id = _current.next_id("tool")
    except Exception:
        return ""
    agent = _open_agent or {}
    _append(
        {
            "type": "tool_call",
            "tool_call_id": tool_id,
            "agent_run_id": agent.get("id") or "",
            "stage_id": agent.get("stage_id") or _stage_id(),
            "iteration": agent.get("iteration") or 0,
            "tool_name": name,
            "arguments": present_arguments(arguments),
            "latency_ms": latency_ms,
            "latency_source": "monotonic",
            "status": status,
            "error": error,
            "result_chars": len(text),
            "result_hash": _digest(text),
            "content_mode": content_mode(),
            **_tool_body(text),
        }
    )
    return tool_id


def note_use(*, name: str, kept: bool, reason: str, used_text: str) -> None:
    """这条模型结论有没有进入报告。同一阶段以最后一条为准。"""
    if _current is None:
        return
    agent = _last_agent or {}
    _append(
        {
            "type": "use",
            "name": name,
            "stage_id": _stage_id() or agent.get("stage_id") or "",
            "agent_run_id": agent.get("id") or "",
            "kept": bool(kept),
            "reason": reason,
            "used_text": present_text(used_text),
            "content_mode": content_mode(),
        }
    )
