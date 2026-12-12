from pathlib import Path

from codeintel.indexing.file_indexer import list_source_files

SEARCHABLE_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".toml"}


def search_code(repo_path: str, keyword: str, *, max_results: int = 50) -> dict:
    """在仓库源码与文档中搜索包含关键词的行。"""
    if not keyword:
        raise ValueError("关键词不能为空")

    root = Path(repo_path)
    matches: list[dict] = []

    for item in list_source_files(repo_path):
        relative_path = item["path"]
        suffix = Path(relative_path).suffix.lower()
        if suffix not in SEARCHABLE_SUFFIXES:
            continue

        file_path = root / relative_path
        try:
            lines = file_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue

        for line_number, line in enumerate(lines, start=1):
            if keyword not in line:
                continue
            matches.append(
                {
                    "path": relative_path,
                    "line": line_number,
                    "text": line.strip(),
                }
            )
            if len(matches) >= max_results:
                return {
                    "query": keyword,
                    "matches": matches,
                    "truncated": True,
                }

    return {"query": keyword, "matches": matches, "truncated": False}