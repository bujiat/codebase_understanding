import json
from pathlib import Path

from codeintel.application.change_event import build_change_event
from codeintel.application.event_analysis import analyze_change_events, mark_still_present
from codeintel.application.event_investigate import investigate_events, judge_themes
from codeintel.application.evolution_collect import collect_evolution_data
from codeintel.application.evolution_deep import build_deep_events
from codeintel.indexing.entry_graph import build_entry_graph
from codeintel.indexing.evolution_summary import build_evolution_document, format_evolution_report
from codeintel.indexing.evolution_summary_legacy import _is_maintenance
from codeintel.indexing.project_summary import read_project_manifest
from codeintel.observe.trace import stage


def run_project_evolution(
    repo_path: str,
    repo_info: dict,
    entry_command: str | None = None,
    *,
    commit: str | None = None,
    months: int = 3,
    min_commits: int = 10,
    use_llm: bool = True,
) -> dict:
    with stage("prepare"):
        manifest = read_project_manifest(repo_path)
        graph = build_entry_graph(repo_path, manifest, entry_command)
        graph["repo_path"] = repo_path
        collected = collect_evolution_data(
            repo_path, graph.get("architecture") or {}, months=months, min_commits=min_commits
        )
        graph.update(collected)
        graph["deep_events"] = build_deep_events(graph)
        flow = graph.get("execution_flow") or []
        graph["change_events"] = [
            build_change_event(repo_path, commit_id, flow, graph)
            for commit_id in window_commit_ids(graph, commit)
        ]
        analyses = analyze_change_events(graph["change_events"])
    if use_llm:
        analyses = investigate_events(repo_path, graph["change_events"], analyses, graph)
        graph["theme_rows"] = judge_themes(repo_path, graph["change_events"])
    with stage("report"):
        mark_still_present(repo_path, repo_info["commit_id"], analyses)
        graph["event_analyses"] = analyses
        document = build_evolution_document(repo_info, graph)
        return {
            "markdown": format_evolution_report(repo_info, manifest, graph, commit=commit),
            "document": document,
        }


def window_commit_ids(graph: dict, commit: str | None = None) -> list[str]:
    """分析窗口里的非维护提交。调用方指定的提交不在窗口内时补上。"""
    commits = (graph.get("evolution_window") or {}).get("commits") or []
    ids = []
    for meta in commits:
        commit_id = meta.get("commit_id") or ""
        if commit_id and not _is_maintenance(meta, graph):
            ids.append(commit_id)
    short = (commit or "")[:12]
    if short and not any(item.startswith(short) or short.startswith(item[:12]) for item in ids):
        ids.append(commit)
    return ids


def write_evolution_outputs(stem: Path, result: dict) -> tuple[Path, Path]:
    stem.write_text(result["markdown"], encoding="utf-8")
    json_path = stem.with_name(f"{stem.stem}.json")
    json_path.write_text(json.dumps(result["document"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return stem, json_path