"""从已有 <stem>-report.json 重渲染 Markdown（不重新调模型）。"""

import json
import sys
from pathlib import Path

from codeintel.indexing.project_summary import analyze_project_structure, format_user_project_analysis, read_project_manifest
from codeintel.repository.git_client import get_repository_info

_GRAPH_KEYS = (
    "primary_command",
    "selection_note",
    "entries",
    "edges",
    "parts",
    "execution_flow",
    "exception_links",
    "model_fallback",
    "architecture",
    "design_changes",
    "history_events",
    "call_site",
    "calls",
)


def _checks(data: dict) -> tuple[dict | None, dict | None, dict | None]:
    description = None
    if data.get("description_check"):
        description = {"ok": True, "text": data["description_check"]}
    motive = None
    if data.get("motive_check"):
        motive = {"ok": True, "text": data["motive_check"]}
    architecture = None
    if data.get("architecture_check"):
        architecture = {
            "ok": True,
            "text": data["architecture_check"],
            "requirements": data.get("requirements_check") or "",
        }
    elif data.get("requirements_check") and data["requirements_check"].strip():
        architecture = {"requirements": data["requirements_check"]}
    return description, motive, architecture


def rerender(json_path: Path) -> None:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    repo_path = data["repository"]["path"]
    info = get_repository_info(repo_path)
    manifest = read_project_manifest(repo_path)
    structure = analyze_project_structure(repo_path)
    graph = {key: data.get(key) for key in _GRAPH_KEYS}
    description, motive, architecture = _checks(data)
    md = format_user_project_analysis(
        info,
        manifest,
        structure,
        graph,
        description,
        motive,
        architecture,
    )
    out = json_path.with_suffix(".md")
    out.write_text(md, encoding="utf-8")
    print(f"已写入 {out}")


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("用法: py scripts/rerender_report.py <report.json> [...]", file=sys.stderr)
        return 1
    for path in argv[1:]:
        rerender(Path(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))