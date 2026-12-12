import fnmatch
import os
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".runs",
    "logs",
    "caches",
}

SKIP_FILES = {".env"}

EXTENSION_TO_LANGUAGE = {
    ".py": "python",
    ".pyi": "python",
    ".md": "markdown",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".json": "json",
    ".toml": "toml",
    ".sh": "shell",
    ".txt": "text",
}

def _gitignore_patterns(root: Path) -> list[str]:
    """只读仓库根目录的 .gitignore。空行、注释和 ! 例外行不生效。"""
    path = root / ".gitignore"
    if not path.is_file():
        return []
    patterns = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or text.startswith("!"):
            continue
        patterns.append(text)
    return patterns


def _pattern_matches(relative: str, is_dir: bool, pattern: str) -> bool:
    dir_only = pattern.endswith("/")
    anchored = pattern.startswith("/")
    body = pattern.strip().lstrip("/").rstrip("/")
    if not body:
        return False
    parts = relative.split("/")
    if any(char in body for char in "*?["):
        if "/" in body:
            return fnmatch.fnmatch(relative, body)
        if anchored and "/" in relative:
            return False
        if dir_only and not is_dir:
            return False
        return fnmatch.fnmatch(parts[-1], body)
    if anchored:
        return relative == body or (dir_only and relative.startswith(body + "/"))
    if dir_only:
        return body in parts[:-1] or (is_dir and parts[-1] == body)
    if "/" in body:
        return relative == body or relative.endswith("/" + body)
    return body in parts


def _ignored(relative: str, is_dir: bool, patterns: list[str]) -> bool:
    return any(_pattern_matches(relative, is_dir, pattern) for pattern in patterns)


def list_source_files(repo_path: str) -> list[dict]:
    """列出仓库里的文件，跳过依赖、缓存、.env 和根目录 .gitignore 排除的路径。"""
    root = Path(repo_path)
    if not root.exists():
        raise FileNotFoundError(f"仓库路径不存在: {repo_path}")

    patterns = _gitignore_patterns(root)
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        kept = []
        for name in dirnames:
            if name in SKIP_DIRS:
                continue
            relative = (Path(dirpath) / name).relative_to(root).as_posix()
            if _ignored(relative, True, patterns):
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            if name in SKIP_FILES:
                continue
            path = Path(dirpath) / name
            relative = path.relative_to(root).as_posix()
            if _ignored(relative, False, patterns):
                continue
            files.append({"path": relative, "size": path.stat().st_size})

    files.sort(key=lambda item: item["path"])
    return files


def detect_languages(repo_path: str) -> dict:
    """根据文件后缀统计语言，并给出主语言。"""
    files = list_source_files(repo_path)

    counts: dict[str, int] = {}
    for item in files:
        suffix = Path(item["path"]).suffix.lower()
        language = EXTENSION_TO_LANGUAGE.get(suffix, "other")
        counts[language] = counts.get(language, 0) + 1

    if not counts:
        return {"primary_language": "unknown", "languages": []}

    primary_language = max(counts, key=lambda name: counts[name])
    languages = [
        {"language": name, "file_count": counts[name]}
        for name in sorted(counts, key=lambda name: (-counts[name], name))
    ]
    return {"primary_language": primary_language, "languages": languages}