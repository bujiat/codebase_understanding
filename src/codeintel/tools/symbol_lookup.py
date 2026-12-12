import re

from codeintel.indexing.code_search import search_code
from codeintel.indexing.symbol_indexer import find_symbol_definitions
from codeintel.repository.git_client import get_repository_info
from codeintel.tools.read_file import ToolError, get_file_content


def get_symbol_definition(repo_path: str, name: str) -> dict:
    """按名字找出函数或类，并读出定义处的 12 行。最多返回 5 处。"""
    if not name:
        raise ToolError("符号名不能为空")

    matches = []
    for item in find_symbol_definitions(repo_path, name)["matches"][:5]:
        snippet = get_file_content(repo_path, item["path"], start_line=item["line"], max_lines=12)
        matches.append(
            {
                "path": item["path"],
                "kind": item["kind"],
                "line": item["line"],
                "text": snippet["text"],
            }
        )
    return {"query": name, "matches": matches}


def find_references(repo_path: str, name: str) -> dict:
    """找出名字出现的行，并去掉函数或类的定义行。"""
    if not name:
        raise ToolError("符号名不能为空")

    defined = {
        (item["path"], item["line"])
        for item in find_symbol_definitions(repo_path, name)["matches"]
    }
    found = search_code(repo_path, name)
    whole_name = re.compile(rf"\b{re.escape(name)}\b")
    matches = [
        item
        for item in found["matches"]
        if (item["path"], item["line"]) not in defined and whole_name.search(item["text"])
    ]
    return {
        "query": name,
        "commit_id": get_repository_info(repo_path)["commit_id"],
        "matches": matches,
        "truncated": found["truncated"],
    }


def trace_feature(repo_path: str, question: str) -> str:
    """按问题里的符号名追踪定义和引用。更深层的动态调用标为未知。"""
    from codeintel.repository.git_client import GitError, get_file_history

    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", question or "")
    chosen = ""
    defined = {"matches": []}
    for token in tokens:
        try:
            defined = get_symbol_definition(repo_path, token)
        except ToolError:
            continue
        if defined["matches"]:
            chosen = token
            break
    lines = ["# 功能追踪"]
    if not chosen:
        lines.append("问题里没有找到同名的函数或类。动态调用没有展开，追踪结果是未知。")
        return "\n".join(lines) + "\n"
    lines.append(f"按符号 `{chosen}` 追踪。只写定义和引用，不把调用顺序写成已经证明的流程。")
    for item in defined["matches"][:3]:
        lines.append(f"- 定义：`{item['kind']}` `{item['path']}:{item['line']}`")
        for row in (item.get("text") or "").splitlines()[:8]:
            if row.strip():
                lines.append(f"  {row.rstrip()}")
    refs = find_references(repo_path, chosen)
    if refs["matches"]:
        lines.append("引用：")
        for item in refs["matches"][:8]:
            lines.append(f"- `{item['path']}:{item['line']}`  {item['text'].strip()}")
        if refs.get("truncated") or len(refs["matches"]) > 8:
            lines.append("- 引用还有更多，这里只列出 8 处。")
    else:
        lines.append("没有找到这个名字在定义之外的引用。")
    path = defined["matches"][0]["path"]
    try:
        history = get_file_history(repo_path, path)
    except GitError as exc:
        lines.append(f"定义所在文件的历史：未知。{exc}")
    else:
        lines.append(f"定义所在文件 `{path}` 最近被改过。提交说明不是原因。")
        for item in history["commits"][:5]:
            lines.append(f"- `{item['commit_id'][:12]}` {item['subject']}")
    lines.append("这个符号内部再调用了谁、数据最后流向哪里：未知。这次没有展开动态调用。")
    return "\n".join(lines) + "\n"
