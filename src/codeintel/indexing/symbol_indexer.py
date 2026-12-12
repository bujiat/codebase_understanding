import ast
from pathlib import Path

from codeintel.indexing.file_indexer import list_source_files


def index_python_symbols(repo_path: str) -> dict:
    """列出仓库中 Python 文件的函数与类定义位置。"""
    root = Path(repo_path)
    symbols: list[dict] = []
    errors: list[dict] = []

    for item in list_source_files(repo_path):
        relative_path = item["path"]
        if not relative_path.endswith(".py"):
            continue

        file_path = root / relative_path
        try:
            source = file_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=relative_path)
        except OSError as exc:
            errors.append({"path": relative_path, "error": str(exc)})
            continue
        except UnicodeDecodeError as exc:
            errors.append({"path": relative_path, "error": f"无法按 UTF-8 解码: {exc}"})
            continue
        except SyntaxError as exc:
            errors.append({"path": relative_path, "error": f"语法错误: {exc.msg}"})
            continue

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append(
                    {
                        "path": relative_path,
                        "kind": "function",
                        "name": node.name,
                        "line": node.lineno,
                    }
                )
            elif isinstance(node, ast.ClassDef):
                symbols.append(
                    {
                        "path": relative_path,
                        "kind": "class",
                        "name": node.name,
                        "line": node.lineno,
                    }
                )

    symbols.sort(key=lambda entry: (entry["path"], entry["line"], entry["name"]))
    return {"symbols": symbols, "errors": errors}


def find_symbol_definitions(repo_path: str, name: str) -> dict:
    """按名称查找函数或类的定义位置。"""
    index = index_python_symbols(repo_path)
    matches = [entry for entry in index["symbols"] if entry["name"] == name]
    return {"query": name, "matches": matches, "errors": index["errors"]}