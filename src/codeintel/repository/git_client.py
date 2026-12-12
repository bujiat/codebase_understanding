import ast
import hashlib
import os
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

_GIT_TIMEOUT = 30
_deadline_at: float | None = None


class GitError(Exception):
    """仓库或 Git 命令无法完成时抛出。"""


def bind_deadline(moment: float | None) -> None:
    """研究循环把总时限传进来。Git 命令不能超过剩余时间。"""
    global _deadline_at
    _deadline_at = moment


def _run_git(repo_path: Path, *args: str, timeout: float | None = None) -> str:
    limit = _GIT_TIMEOUT if timeout is None else timeout
    if _deadline_at is not None:
        limit = min(limit, max(0.1, _deadline_at - time.monotonic()))
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=repo_path,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=limit,
        )
    except FileNotFoundError as exc:
        raise GitError("未找到 git 命令") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError("git 命令超时") from exc
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or exc.stdout or "").strip()
        raise GitError(message or "git 命令失败") from exc
    return completed.stdout


def _clone_root() -> Path:
    override = os.environ.get("CODEINTEL_CLONE_ROOT", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".cache" / "codeintel" / "repos"


def _remote_key(repo: str) -> str:
    text = repo.strip().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    if text.startswith("git@"):
        path = text.split(":", 1)[-1]
    elif "://" in text:
        path = urlparse(text).path.strip("/")
    else:
        path = str(Path(text).resolve()).replace("\\", "/")
    parts = [part for part in path.split("/") if part and part != "."]
    name = parts[-1] if parts else "repo"
    owner = parts[-2] if len(parts) > 1 else "local"
    digest = hashlib.sha256(path.lower().encode("utf-8")).hexdigest()[:8]
    return f"{owner}__{name}__{digest}"


def _same_remote(left: str, right: str) -> bool:
    def norm(value: str) -> str:
        text = value.strip().rstrip("/").replace("\\", "/")
        if text.endswith(".git"):
            text = text[:-4]
        if "://" not in text and not text.startswith("git@"):
            try:
                text = str(Path(text).resolve()).replace("\\", "/")
            except OSError:
                pass
        return text.lower()

    return norm(left) == norm(right)


def _origin(root: Path) -> str:
    try:
        return _run_git(root, "remote", "get-url", "origin").strip()
    except GitError:
        return ""


def prepare_repo(repo: str) -> str:
    """本地工作区直接返回路径。远程地址克隆到用户缓存，并核对远程地址。"""
    path = Path(repo)
    if path.exists() and (path / ".git").exists():
        return str(path)
    destination = _clone_root() / _remote_key(repo)
    if destination.exists():
        if (destination / ".git").exists():
            remote = _origin(destination)
            if remote and _same_remote(remote, repo):
                return str(destination)
            if remote:
                raise GitError(f"克隆目录已存在但远程地址不一致: {destination}")
        raise GitError(f"克隆目录已存在但不是可用仓库: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        _run_git(destination.parent, "clone", repo, destination.name, timeout=120)
    except GitError as exc:
        raise GitError(f"克隆失败：{exc}") from exc
    return str(destination)


def get_repository_info(repo_path: str) -> dict:
    """返回仓库路径、当前分支、当前提交和远程地址。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")

    commit_id = _run_git(root, "rev-parse", "HEAD").strip()
    branch = _run_git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    remote_names = [line for line in _run_git(root, "remote").splitlines() if line]
    remote_url = ""
    if remote_names:
        remote_url = _run_git(root, "remote", "get-url", remote_names[0]).strip()
    porcelain = _run_git(root, "status", "--porcelain").strip()
    tags = [line for line in _run_git(root, "tag", "--points-at", "HEAD").splitlines() if line]
    return {
        "path": str(root),
        "branch": branch,
        "commit_id": commit_id,
        "remote_url": remote_url,
        "dirty": bool(porcelain),
        "tags": tags,
    }


def get_commit_info(repo_path: str, commit_id: str) -> dict:
    """返回一次提交的说明、作者、时间和修改的文件名。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")

    metadata = _run_git(root, "show", "-s", "--format=%H%n%s%n%an%n%aI", commit_id)
    commit_hash, subject, author, date = metadata.splitlines()[:4]
    parent = ""
    try:
        parent = _run_git(root, "rev-parse", "--verify", f"{commit_hash}^").strip()
    except GitError:
        parent = ""
    files = _run_git(
        root,
        "diff-tree",
        "--root",
        "--no-commit-id",
        "--name-only",
        "-r",
        "-m",
        "--first-parent",
        commit_id,
    )
    return {
        "commit_id": commit_hash,
        "parent": parent,
        "subject": subject,
        "author": author,
        "date": date,
        "files": [line for line in files.splitlines() if line],
    }


def get_commit_diff(repo_path: str, commit_id: str) -> dict:
    """返回一次提交里每个文件的变更状态和完整差异。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")

    commit_hash = _run_git(root, "rev-parse", "--verify", f"{commit_id}^{{commit}}").strip()
    name_status = _run_git(
        root,
        "diff-tree",
        "--root",
        "--no-commit-id",
        "--name-status",
        "-r",
        "-M",
        "-m",
        "--first-parent",
        commit_hash,
    )
    patch = _run_git(
        root,
        "diff-tree",
        "--root",
        "--no-commit-id",
        "--patch",
        "-r",
        "-M",
        "-m",
        "--first-parent",
        commit_hash,
    )
    files = []
    for line in name_status.splitlines():
        if not line:
            continue
        status, *paths = line.split("\t")
        item = {"status": status, "path": paths[-1]}
        if len(paths) == 2:
            item["old_path"] = paths[0]
        files.append(item)
    return {"commit_id": commit_hash, "files": files, "patch": patch}


def get_file_history(repo_path: str, file_path: str) -> dict:
    """返回一个文件从新到旧被哪些提交改过。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")

    relative_path = file_path.replace("\\", "/")
    output = _run_git(
        root,
        "log",
        "--follow",
        "--format=%H%n%s%n%an%n%aI",
        "--",
        relative_path,
    )
    lines = output.splitlines()
    if not lines:
        raise GitError(f"没有这个文件的历史: {file_path}")
    if len(lines) % 4 != 0:
        raise GitError("无法解析文件历史")

    commits = []
    for start in range(0, len(lines), 4):
        commit_hash, subject, author, date = lines[start : start + 4]
        commits.append(
            {
                "commit_id": commit_hash,
                "subject": subject,
                "author": author,
                "date": date,
            }
        )
    return {"path": relative_path, "commits": commits}


def list_commits(repo_path: str, limit: int = 20) -> dict:
    """返回当前提交，以及从新到旧的若干条提交说明。"""
    if limit < 1:
        raise GitError("条数必须大于 0")
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")

    head = _run_git(root, "rev-parse", "HEAD").strip()
    commits = list_commits_detailed(repo_path, limit=limit)
    return {"commit_id": head, "commits": commits, "truncated": len(commits) >= limit}


def list_commits_detailed(repo_path: str, *, limit: int = 50, since: str | None = None) -> list[dict]:
    """从新到旧列出提交，含时间与说明。"""
    if limit < 1:
        raise GitError("条数必须大于 0")
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")
    args = ["log", f"-n{limit}", "--format=%H%x09%aI%x09%s"]
    if since:
        args[1:1] = [f"--since={since}"]
    output = _run_git(root, *args)
    commits = []
    for line in output.splitlines():
        if not line:
            continue
        commit_id, _, rest = line.partition("\t")
        committed_at, _, subject = rest.partition("\t")
        commits.append({"commit_id": commit_id, "committed_at": committed_at, "subject": subject})
    return commits


def resolve_evolution_window(repo_path: str, *, months: int = 3, min_commits: int = 10) -> dict:
    """以当前时间为终点：往前 months 个月内的提交；不足 min_commits 条则取最近 min_commits 条。"""
    if months < 1 or min_commits < 1:
        raise GitError("months 与 min_commits 必须大于 0")
    since_arg = f"{months} months ago"
    in_period = list_commits_detailed(repo_path, limit=500, since=since_arg)
    if len(in_period) >= min_commits:
        commits = in_period
        rule = f"以当前时间为终点，往前 {months} 个月内的全部提交"
    else:
        commits = list_commits_detailed(repo_path, limit=min_commits)
        rule = f"以当前时间为终点，往前 {months} 个月内不足 {min_commits} 条，改取最近 {min_commits} 条"
    if not commits:
        return {
            "months": months,
            "min_commits": min_commits,
            "rule": rule,
            "commit_count": 0,
            "from_date": None,
            "to_date": None,
            "commits": [],
        }
    return {
        "months": months,
        "min_commits": min_commits,
        "rule": rule,
        "commit_count": len(commits),
        "from_date": commits[-1]["committed_at"][:10],
        "to_date": commits[0]["committed_at"][:10],
        "commits": commits,
    }


def recent_name_status(repo_path: str, limit: int = 40) -> list[dict]:
    """最近若干次提交改了哪些文件。只取状态和路径，不取完整差异。"""
    if limit < 1:
        raise GitError("条数必须大于 0")
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")
    output = _run_git(
        root,
        "log",
        f"-n{limit}",
        "--name-status",
        "--format=COMMIT %H %s",
        "--diff-filter=ACDMRT",
    )
    commits: list[dict] = []
    current: dict | None = None
    for line in output.splitlines():
        if line.startswith("COMMIT "):
            commit_id, _, subject = line[7:].partition(" ")
            current = {"commit_id": commit_id, "subject": subject, "files": []}
            commits.append(current)
            continue
        if not line or current is None:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        current["files"].append({"status": parts[0][:1], "path": parts[-1]})
    return commits


def compare_revisions(repo_path: str, base: str, head: str) -> dict:
    """比较两个提交改了哪些文件。最多返回 100 个文件。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")

    base_hash = _run_git(root, "rev-parse", "--verify", f"{base}^{{commit}}").strip()
    head_hash = _run_git(root, "rev-parse", "--verify", f"{head}^{{commit}}").strip()
    output = _run_git(root, "diff", "--name-status", base_hash, head_hash)
    files = []
    for line in output.splitlines():
        if not line:
            continue
        status, *paths = line.split("\t")
        if not paths:
            continue
        item = {"status": status, "path": paths[-1]}
        if len(paths) == 2:
            item["old_path"] = paths[0]
        files.append(item)
    return {
        "base": base_hash,
        "head": head_hash,
        "files": files[:100],
        "truncated": len(files) > 100,
    }


def first_hunk(repo_path: str, file_path: str, commit_id: str) -> dict:
    """一个文件相对父提交的前几段增删行。没有父提交或没有差异时，两边都是空的。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")
    relative_path = file_path.replace("\\", "/")
    try:
        output = _run_git(root, "diff", "--unified=0", f"{commit_id}^", commit_id, "--", relative_path)
    except GitError:
        return {"before": [], "after": []}
    before: list[str] = []
    after: list[str] = []
    hunks = 0
    for line in output.splitlines():
        if line.startswith("@@"):
            hunks += 1
            if hunks > 4:
                break
            continue
        if hunks == 0 or line.startswith(("diff ", "index ", "---", "+++")):
            continue
        text = line[1:].strip()
        if not text:
            continue
        if line.startswith("-") and len(before) < 12:
            before.append(text[:160])
        elif line.startswith("+") and len(after) < 12:
            after.append(text[:160])
    return {"before": before, "after": after}


def get_file_at_commit(repo_path: str, file_path: str, commit_id: str) -> dict:
    """返回文件在某一次提交中的文本内容。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")

    relative_path = file_path.replace("\\", "/")
    commit_hash = _run_git(root, "rev-parse", "--verify", f"{commit_id}^{{commit}}").strip()
    try:
        content = _run_git(root, "show", f"{commit_hash}:{relative_path}")
    except UnicodeDecodeError as exc:
        raise GitError(f"这个文件不是文本: {relative_path}") from exc
    return {"path": relative_path, "commit_id": commit_hash, "content": content}


def read_file_at_commit(
    repo_path: str,
    commit_id: str,
    file_path: str,
    *,
    start_line: int = 1,
    max_lines: int = 80,
) -> dict:
    """读取指定提交中的文件片段。不读工作区。"""
    if start_line < 1 or max_lines < 1:
        raise GitError("起始行和行数都必须大于 0")
    loaded = get_file_at_commit(repo_path, file_path, commit_id)
    lines = loaded["content"].splitlines()
    if lines and start_line > len(lines):
        raise GitError(f"起始行超出文件长度: {loaded['path']} 共 {len(lines)} 行")
    chunk = lines[start_line - 1 : start_line - 1 + min(max_lines, 200)]
    return {
        "path": loaded["path"],
        "commit_id": loaded["commit_id"],
        "start_line": start_line,
        "text": "\n".join(chunk),
        "total_lines": len(lines),
    }


def commit_files(repo_path: str, commit_id: str) -> dict:
    """一次提交修改的全部文件。状态来自该提交，不看工作区。"""
    diff = get_commit_diff(repo_path, commit_id)
    return {"commit_id": diff["commit_id"], "files": diff["files"]}


def commit_patch(repo_path: str, commit_id: str, file_path: str = "", *, max_lines: int = 400) -> dict:
    """指定提交的 diff。给出路径时只含该文件。过长则截断。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")
    commit_hash = _run_git(root, "rev-parse", "--verify", f"{commit_id}^{{commit}}").strip()
    args = ["diff", "--unified=3", f"{commit_hash}^", commit_hash]
    relative = file_path.replace("\\", "/") if file_path else ""
    if relative:
        args.extend(["--", relative])
    try:
        patch = _run_git(root, *args)
    except GitError:
        patch = ""
    if not patch:
        fallback = ["diff-tree", "--root", "--no-commit-id", "--patch", "-r", "-M", "-m", "--first-parent", commit_hash]
        if relative:
            fallback.extend(["--", relative])
        try:
            patch = _run_git(root, *fallback)
        except GitError:
            patch = ""
    rows = patch.splitlines()
    headers = [line for line in rows if line.startswith("@@")]
    truncated = len(rows) > max_lines
    if truncated:
        patch = "\n".join(rows[:max_lines])
    return {
        "commit_id": commit_hash,
        "path": relative,
        "patch": patch,
        "truncated": truncated,
        "line_count": len(rows),
        "hunk_count": len(headers),
        "hunk_headers": headers[:40],
    }


def compare_file(repo_path: str, file_path: str, base: str, head: str) -> dict:
    """同一文件在两个提交下的差异。某一端不存在时该端为空。"""
    root = Path(repo_path)
    if not (root / ".git").exists():
        raise GitError(f"不是 Git 仓库: {repo_path}")
    relative = file_path.replace("\\", "/")
    base_hash = _run_git(root, "rev-parse", "--verify", f"{base}^{{commit}}").strip()
    head_hash = _run_git(root, "rev-parse", "--verify", f"{head}^{{commit}}").strip()

    def _show(commit_hash: str) -> tuple[str, bool]:
        spec = f"{commit_hash}:{relative}"
        try:
            _run_git(root, "cat-file", "-e", spec)
        except GitError:
            return "", True
        try:
            return _run_git(root, "show", spec), False
        except GitError:
            return "", True

    before, before_missing = _show(base_hash)
    after, after_missing = _show(head_hash)
    try:
        patch = _run_git(root, "diff", "--unified=3", base_hash, head_hash, "--", relative)
    except GitError:
        patch = ""
    return {
        "path": relative,
        "base": base_hash,
        "head": head_hash,
        "before": before,
        "after": after,
        "patch": patch,
        "before_missing": before_missing,
        "after_missing": after_missing,
    }


def read_symbol_at_commit(repo_path: str, commit_id: str, file_path: str, symbol: str) -> dict:
    """在指定提交的文件里取出函数或类。找不到则 found 为假，不回退工作区。"""
    loaded = get_file_at_commit(repo_path, file_path, commit_id)
    found = _symbol_in_source(loaded["content"], symbol)
    found["path"] = loaded["path"]
    found["commit_id"] = loaded["commit_id"]
    found["symbol"] = symbol
    return found


def node_symbol(source: str, tree: ast.AST, node: ast.AST) -> dict:
    """用已经定位到的节点取源码，不再按函数名重查。"""
    record = _node_record(source, node)
    record["symbol"] = _qualified_name(tree, node)
    return record


def _qualified_name(tree: ast.AST, node: ast.AST) -> str:
    parents: dict[ast.AST, ast.AST] = {}
    for current in ast.walk(tree):
        for child in ast.iter_child_nodes(current):
            parents[child] = current
    names: list[str] = []
    current: ast.AST | None = node
    while isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        names.append(current.name)
        current = parents.get(current)
    return ".".join(reversed(names))


def _node_record(source: str, node: ast.AST) -> dict:
    end = getattr(node, "end_lineno", None) or node.lineno
    lines = source.splitlines()
    return {
        "found": True,
        "kind": type(node).__name__,
        "line_start": node.lineno,
        "line_end": end,
        "text": "\n".join(lines[node.lineno - 1 : end]),
    }


def _symbol_in_source(source: str, symbol: str) -> dict:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {"found": False, "reason": "该版本无法解析"}
    nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    if "." in symbol:
        matches = [node for node in nodes if _qualified_name(tree, node) == symbol]
    else:
        matches = [node for node in nodes if node.name == symbol]
    if len(matches) > 1:
        return {"found": False, "reason": "同名符号无法唯一定位"}
    if not matches:
        return {"found": False, "reason": "该版本中没有这个符号"}
    return _node_record(source, matches[0])
