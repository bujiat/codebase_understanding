"""ChangeEvent 只保存客观事实。模型结论放在 EventAnalysis，不写进这里。"""

from __future__ import annotations

import ast
import re

from codeintel.repository.git_client import GitError, commit_files, commit_patch, get_commit_info, get_file_at_commit, node_symbol

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))?")
_SOURCE = {
    ".py": "python",
    ".go": "go",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".rs": "rust",
    ".java": "java",
    ".rb": "ruby",
    ".php": "php",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cs": "csharp",
    ".swift": "swift",
    ".kt": "kotlin",
    ".scala": "scala",
    ".sh": "shell",
}
_CONFIG_EXT = {".yaml", ".yml", ".toml", ".ini", ".cfg"}
_CONFIG_NAMES = {"pyproject.toml", "package.json", "go.mod", "cargo.toml", "pom.xml", "composer.json"}
_DOC_EXT = {".md", ".rst", ".adoc"}
_STATUS = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "C": "copied", "T": "typechanged"}


def build_change_event(repo_path: str, commit_id: str, flow: list[dict], graph: dict | None = None) -> dict:
    listed = commit_files(repo_path, commit_id)
    resolved = listed["commit_id"]
    try:
        info = get_commit_info(repo_path, resolved)
    except GitError:
        info = {}
    parent = info.get("parent") or ""
    files = [_file_fact(repo_path, resolved, parent, item, flow) for item in listed["files"]]
    touched = [row["flow_step"] for row in files if row.get("flow_step")]
    return {
        "commit_id": resolved,
        "parent": parent,
        "subject": info.get("subject") or "",
        "committed_at": info.get("date") or "",
        "files": files,
        "tests": [row["path"] for row in files if row["role"] == "test"],
        "config": [row["path"] for row in files if row["role"] == "config"],
        "docs": [row["path"] for row in files if row["role"] == "doc"],
        "unrecognized": [row["path"] for row in files if row["role"] == "unrecognized"],
        "relations": _relations(files),
        "system_slice": {
            "command": (graph or {}).get("primary_command"),
            "loop": [step.get("name") or step.get("text") or "" for step in flow[:8]],
            "touched_steps": touched,
            "note": "loop 和 flow_step 来自当前 HEAD，不是该提交当时的结构。对不上时 flow_step 为空。",
        },
    }


def theme_candidates(events: list[dict]) -> list[dict]:
    """相同步骤或相同文件不能单独成主题。候选只来自两边 diff 或符号里能对上的名字。"""
    found = []
    seen_pairs: set[tuple[str, str]] = set()
    for left, right in _pairs(events):
        pair = tuple(sorted((left["commit_id"][:12], right["commit_id"][:12])))
        if pair in seen_pairs:
            continue
        link = _cross_link(left, right)
        if not link:
            continue
        seen_pairs.add(pair)
        found.append(
            {
                "commits": list(pair),
                "confirmed": False,
                "reason": "cross_identifier",
                "evidence": sorted(link)[:4],
            }
        )
    return found


def _pairs(events: list[dict]):
    for index, left in enumerate(events):
        for right in events[index + 1 :]:
            yield left, right


def _steps(event: dict) -> list[str]:
    return [step for step in (event.get("system_slice") or {}).get("touched_steps") or [] if step]


def _cross_link(left: dict, right: dict) -> set[str]:
    left_names = _idents(_patches(left)) | _symbols(left)
    right_names = _idents(_patches(right)) | _symbols(right)
    shared = left_names & right_names
    borrowed = (_idents(_patches(left)) & _idents(_details(right))) | (_idents(_patches(right)) & _idents(_details(left)))
    return shared | borrowed


def _symbols(event: dict) -> set[str]:
    found = set()
    for item in event.get("files") or []:
        if item.get("symbol"):
            found.add(item["symbol"])
        for name in item.get("symbols") or []:
            if isinstance(name, str) and name:
                found.add(name)
    return found


def _patches(event: dict) -> str:
    return "\n".join(item.get("patch_excerpt") or "" for item in event.get("files") or [])


def _details(event: dict) -> str:
    return "\n".join(item.get("flow_detail") or "" for item in event.get("files") or [])


def _idents(text: str) -> set[str]:
    skip = {
        "Exception",
        "BaseException",
        "Error",
        "KeyboardInterrupt",
        "StopIteration",
        "Note",
        "Your",
        "This",
        "That",
        "With",
        "From",
        "MUST",
        "TODO",
        "FIXME",
        "JSON",
        "HTTP",
        "NULL",
        "True",
        "False",
        "None",
    }
    found = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", text))
    return {item for item in found if item not in skip and (item[:1].isupper() or "_" in item)}


def _relations(files: list[dict]) -> list[dict]:
    links = []
    for left in files:
        names = {name for name in [left.get("symbol") or "", *_stem(left.get("path") or "")] if len(name) >= 4}
        for right in files:
            if right is left:
                continue
            text = right.get("patch_excerpt") or ""
            hit = sorted(name for name in names if name in text)
            if hit:
                links.append({"from": left["path"], "to": right["path"], "names": hit[:3]})
            if len(links) >= 12:
                return links
    return links


def _stem(path: str) -> list[str]:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    base = name.rsplit(".", 1)[0]
    return [base] if base and base != name else []


def _file_fact(repo: str, commit: str, parent: str, item: dict, flow: list[dict]) -> dict:
    path = item["path"].replace("\\", "/")
    status = _status(item.get("status") or "")
    old_path = (item.get("old_path") or "").replace("\\", "/")
    loaded = _load_patch(repo, commit, path, old_path)
    patch = loaded.get("patch") or ""
    ranges = _ranges(loaded.get("hunk_headers") or [])
    binary = _looks_binary(patch)
    role, language, recognized = _classify(path, patch, binary)
    if status == "deleted":
        symbol = _symbol_on_ranges(
            repo, parent or commit, path, language, ranges, use_old=True, lines=_changed_line_numbers(patch, use_old=True)
        )
    else:
        symbol = _symbol_on_ranges(
            repo, commit, path, language, ranges, use_old=False, lines=_changed_line_numbers(patch, use_old=False)
        )
    mapping = _map_change(path, old_path, status, symbol, flow)
    if not recognized:
        mapping = {**mapping, "uncertainty": "unknown", "historical_structure": mapping.get("historical_structure") or "unrecognized"}
    elif language and language != "python" and not symbol.get("found"):
        mapping = {
            "grain": "file",
            "uncertainty": "medium",
            "flow_step": mapping.get("flow_step") or "",
            "flow_detail": mapping.get("flow_detail") or "",
            "historical_structure": "no_symbol_index",
        }
    excerpt_rows = patch.splitlines()[:80]
    return {
        "path": path,
        "old_path": old_path,
        "status": status,
        "role": role,
        "language": language,
        "recognized": recognized,
        "binary": binary,
        "symbol": symbol.get("symbol") or "",
        "symbols": symbol.get("containers") or [],
        "symbol_lines": [symbol.get("line_start"), symbol.get("line_end")] if symbol.get("found") else [],
        "added_asserts": _added_asserts(patch),
        "mapping_grain": mapping["grain"],
        "mapping_uncertainty": mapping["uncertainty"],
        "flow_step": mapping["flow_step"],
        "flow_detail": mapping["flow_detail"],
        "historical_structure": mapping["historical_structure"],
        "current_head_only": bool(mapping.get("flow_step")),
        "hunk_count": loaded.get("hunk_count") or len(ranges),
        "changed_ranges": ranges,
        "patch_truncated": bool(loaded.get("truncated")),
        "patch_line_count": loaded.get("line_count") or 0,
        "patch_excerpt": "" if binary else "\n".join(excerpt_rows),
    }


def _load_patch(repo: str, commit: str, path: str, old_path: str) -> dict:
    try:
        loaded = commit_patch(repo, commit, path, max_lines=400)
    except GitError:
        loaded = {"patch": "", "truncated": False, "hunk_count": 0, "hunk_headers": [], "line_count": 0}
    if loaded.get("patch") or not old_path:
        return loaded
    try:
        other = commit_patch(repo, commit, old_path, max_lines=400)
    except GitError:
        return loaded
    return other or loaded


def _ranges(headers: list[str]) -> list[dict]:
    rows = []
    for header in headers:
        match = _HUNK.search(header)
        if not match:
            continue
        rows.append(
            {
                "old_start": int(match.group(1)),
                "old_count": int(match.group(2) or "1"),
                "new_start": int(match.group(3)),
                "new_count": int(match.group(4) or "1"),
            }
        )
    return rows


def _changed_line_numbers(patch: str, *, use_old: bool) -> list[int]:
    found = []
    old_line = new_line = 0
    for line in patch.splitlines():
        match = _HUNK.search(line) if line.startswith("@@") else None
        if match:
            old_line = int(match.group(1))
            new_line = int(match.group(3))
            continue
        if not line or line.startswith(("diff ", "index ", "---", "+++", "\\")):
            continue
        if line.startswith("+"):
            if not use_old:
                found.append(new_line)
            new_line += 1
            continue
        if line.startswith("-"):
            if use_old:
                found.append(old_line)
            old_line += 1
            continue
        old_line += 1
        new_line += 1
    return found


def _symbol_on_ranges(
    repo: str,
    commit: str,
    path: str,
    language: str,
    ranges: list[dict],
    *,
    use_old: bool,
    lines: list[int] | None = None,
) -> dict:
    if language != "python" or not commit or (not ranges and not lines):
        return {"found": False}
    try:
        loaded = get_file_at_commit(repo, path, commit)
        source = loaded["content"]
        tree = ast.parse(source)
    except (GitError, SyntaxError):
        return {"found": False}
    covering = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        end = getattr(node, "end_lineno", None) or node.lineno
        hit = any(node.lineno <= line <= end for line in lines) if lines is not None else _overlaps(node.lineno, end, ranges, use_old)
        if hit:
            covering.append(node)
    if not covering:
        return {"found": False}
    covering.sort(key=lambda node: ((getattr(node, "end_lineno", None) or node.lineno) - node.lineno, -node.lineno))
    records = [node_symbol(source, tree, node) for node in covering]
    primary = records[0]
    if sum(1 for item in records if item["symbol"] == primary["symbol"]) > 1:
        return {"found": False, "reason": "同名符号无法唯一定位", "symbol": primary["symbol"]}
    names = []
    for item in records:
        if item["symbol"] not in names:
            names.append(item["symbol"])
        if len(names) >= 6:
            break
    primary["path"] = loaded["path"]
    primary["commit_id"] = loaded["commit_id"]
    primary["containers"] = names
    return primary


def _overlaps(start: int, end: int, ranges: list[dict], use_old: bool) -> bool:
    for item in ranges:
        origin = item["old_start"] if use_old else item["new_start"]
        count = item["old_count"] if use_old else item["new_count"]
        stop = origin + max(count, 1) - 1
        if start <= stop and origin <= end:
            return True
    return False


def _map_change(path: str, old_path: str, status: str, symbol: dict, flow: list[dict]) -> dict:
    """用提交里的函数名对当前步骤。对不上就不借用同文件的其他函数。"""
    names = list(symbol.get("containers") or [])
    for name in names:
        step = _step_named(path, name, flow)
        if not step:
            continue
        nested = name != names[0]
        return {
            "grain": "symbol",
            "uncertainty": "medium" if nested else "low",
            "historical_structure": "current_head_symbol",
            **step,
        }
    if symbol.get("found"):
        return _unmapped("symbol_not_in_current_flow")
    here = [_step_fields(step) for step in flow if _same_path(step.get("path") or "", path)]
    old = [_step_fields(step) for step in flow if old_path and _same_path(step.get("path") or "", old_path)]
    if len(here) == 1:
        return {"grain": "file", "uncertainty": "medium", "historical_structure": "current_head_file", **here[0]}
    if len(old) == 1:
        return {"grain": "file", "uncertainty": "high", "historical_structure": "renamed_or_moved", **old[0]}
    if status == "renamed":
        return _unmapped("renamed_unmapped")
    if len(here) > 1:
        return _unmapped("ambiguous_file")
    return _unmapped("")


def _step_named(path: str, name: str, flow: list[dict]) -> dict:
    tail = name.split(".")[-1]
    exact = []
    loose = []
    for step in flow:
        if not _same_path(step.get("path") or "", path):
            continue
        step_name = step.get("name") or ""
        if step_name == name or step_name.endswith("." + name):
            exact.append(step)
        elif step_name.split(".")[-1] == tail:
            loose.append(step)
    chosen = exact or (loose if len(loose) == 1 else [])
    return _step_fields(chosen[0]) if len(chosen) == 1 else {}


def _unmapped(history: str) -> dict:
    return {"grain": "none", "uncertainty": "unknown", "flow_step": "", "flow_detail": "", "historical_structure": history}


def _added_asserts(patch: str) -> list[str]:
    found = []
    for line in patch.splitlines():
        if line.startswith("+") and not line.startswith("+++") and "assert" in line:
            found.append(line[1:].strip()[:160])
        if len(found) >= 4:
            break
    return found


def _step_fields(step: dict) -> dict:
    return {"flow_step": step.get("name") or step.get("text") or "", "flow_detail": step.get("text") or ""}


def _same_path(left: str, right: str) -> bool:
    a = left.replace("\\", "/").strip("/")
    b = right.replace("\\", "/").strip("/")
    if not a or not b:
        return False
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def _classify(path: str, patch: str, binary: bool) -> tuple[str, str, bool]:
    if binary:
        return "binary", "", True
    text = path.replace("\\", "/").lower()
    suffix = "." + text.rsplit(".", 1)[-1] if "." in text.rsplit("/", 1)[-1] else ""
    name = text.rsplit("/", 1)[-1]
    if _is_test_path(text):
        return "test", _SOURCE.get(suffix, ""), True
    if suffix in _DOC_EXT or "/docs/" in f"/{text}" or text.startswith("docs/"):
        return "doc", "", True
    if suffix != ".py" and (name in _CONFIG_NAMES or suffix in _CONFIG_EXT or "/config/" in f"/{text}"):
        return "config", suffix.lstrip("."), True
    if suffix == ".json":
        return ("config", "json", True) if "config" in text else ("data", "json", True)
    if suffix in _SOURCE:
        return "implementation", _SOURCE[suffix], True
    if "+#!" in patch[:240] or patch.startswith("#!"):
        return "implementation", "", True
    return "unrecognized", "", False


def _is_test_path(text: str) -> bool:
    parts = text.split("/")
    name = parts[-1]
    if any(part in {"test", "tests", "spec", "__tests__"} for part in parts):
        return True
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name.endswith("_test.go")
        or name.endswith("_test.rs")
        or ".test." in name
        or ".spec." in name
    )


def _looks_binary(patch: str) -> bool:
    return "Binary files " in patch or "GIT binary patch" in patch


def _status(flag: str) -> str:
    letter = (flag or "M")[:1]
    return _STATUS.get(letter, "unknown")
