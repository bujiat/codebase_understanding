from pathlib import Path


class ToolError(Exception):
    """查询参数非法或文件读不出来时抛出。"""


def get_file_content(repo_path: str, file_path: str, *, start_line: int = 1, max_lines: int = 80) -> dict:
    """读取仓库内某个文本文件的一段。一次最多 200 行。"""
    root = Path(repo_path).resolve()
    if not root.is_dir():
        raise ToolError(f"仓库路径不存在: {repo_path}")
    if start_line < 1 or max_lines < 1:
        raise ToolError("起始行和行数都必须大于 0")

    target = (root / file_path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise ToolError(f"文件不存在或不在仓库内: {file_path}")

    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ToolError(f"这个文件不是文本: {file_path}") from exc

    if lines and start_line > len(lines):
        raise ToolError(f"起始行超出文件长度: {file_path} 共 {len(lines)} 行")

    chunk = lines[start_line - 1 : start_line - 1 + min(max_lines, 200)]
    return {
        "path": target.relative_to(root).as_posix(),
        "start_line": start_line,
        "text": "\n".join(chunk),
        "total_lines": len(lines),
    }
