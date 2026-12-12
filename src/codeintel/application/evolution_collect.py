"""在指定提交窗口内采集架构与代码演进事件（对齐交付标准：多提交、可聚合）。"""

from __future__ import annotations

from codeintel.application import project_analysis as pa
from codeintel.repository.git_client import GitError, get_file_at_commit, recent_name_status, resolve_evolution_window


def collect_evolution_data(
    repo_path: str,
    architecture: dict,
    *,
    months: int = 3,
    min_commits: int = 10,
) -> dict:
    window = resolve_evolution_window(repo_path, months=months, min_commits=min_commits)
    commit_ids = [item["commit_id"] for item in window["commits"]]
    commit_set = set(commit_ids)
    by_id = {item["commit_id"]: item for item in window["commits"]}

    fetch_limit = min(max(len(commit_ids) + 10, min_commits), 500)
    name_rows = recent_name_status(repo_path, fetch_limit)
    files_by_commit = {
        row["commit_id"]: row["files"] for row in name_rows if row["commit_id"] in commit_set
    }

    chore_ids: list[str] = []
    history_events: list[dict] = []
    seen_new_paths: set[str] = set()
    seen_fixup: set[str] = set()

    for commit_id in reversed(commit_ids):
        meta = by_id[commit_id]
        commit = {
            "commit_id": commit_id,
            "subject": meta["subject"],
            "committed_at": meta["committed_at"],
        }
        files = files_by_commit.get(commit_id, [])
        if _is_chore_only(files):
            chore_ids.append(commit_id)
            continue

        for item in files:
            if item["status"] != "A" or not pa._program_path(item["path"]):
                continue
            if item["path"] in seen_new_paths:
                continue
            event = pa._new_file_event(repo_path, commit, item["path"])
            if event:
                event["committed_at"] = meta["committed_at"]
                history_events.append(event)
                seen_new_paths.add(item["path"])

        tests = [item["path"] for item in files if item["path"].endswith(".py") and pa._test_path(item["path"])]
        sources = [item["path"] for item in files if pa._program_path(item["path"])]
        if tests and sources:
            event = pa._paired_event(repo_path, commit, tests[0], sources[0])
            if event:
                event["committed_at"] = meta["committed_at"]
                key = event.get("commit_id", "") + ":" + event.get("source_path", "")
                if key not in seen_fixup:
                    history_events.append(event)
                    seen_fixup.add(key)

        update = _update_event(commit, files)
        if update:
            history_events.append(update)

    design_changes = _design_changes_in_window(
        repo_path, architecture, window["commits"], files_by_commit
    )
    return {
        "evolution_window": window,
        "chore_commit_ids": chore_ids,
        "design_changes": design_changes,
        "history_events": history_events,
    }


def _meaningful_path(path: str) -> bool:
    return bool((path or "").replace("\\", "/").strip("/"))


def _is_chore_only(files: list[dict]) -> bool:
    return not files


def _update_event(commit: dict, files: list[dict]) -> dict | None:
    subject = (commit.get("subject") or "").lower()
    if subject.startswith("bump version"):
        return None
    changed = [item["path"] for item in files if _meaningful_path(item["path"])]
    if not changed:
        return None
    return {
        "kind": "update",
        "committed_at": commit["committed_at"],
        "commit_id": commit["commit_id"],
        "subject": commit["subject"],
        "paths": changed[:20],
    }


def _design_changes_in_window(
    repo_path: str,
    architecture: dict,
    commits: list[dict],
    files_by_commit: dict[str, list[dict]],
) -> list[dict]:
    tables = architecture.get("registries") or []
    if not tables:
        return []
    changes: list[dict] = []
    for table in tables:
        path = table["path"]
        name = table["name"]
        norm = path.replace("\\", "/")
        for meta in commits:
            commit_id = meta["commit_id"]
            touched = {
                item["path"].replace("\\", "/")
                for item in files_by_commit.get(commit_id, [])
            }
            if norm not in touched and path not in touched:
                continue
            try:
                after = get_file_at_commit(repo_path, path, commit_id)["content"]
                before = get_file_at_commit(repo_path, path, f"{commit_id}^")["content"]
            except GitError:
                continue
            new = pa._table_entries(after, name)
            old = pa._table_entries(before, name)
            if new is None or old is None:
                continue
            added = sorted(set(new) - set(old))
            removed = sorted(set(old) - set(new))
            changed = sorted(key for key in set(new) & set(old) if new[key] != old[key])
            if not added and not removed and not changed:
                continue
            changes.append(
                {
                    "table": name,
                    "path": path,
                    "commit_id": commit_id,
                    "subject": meta["subject"],
                    "committed_at": meta["committed_at"],
                    "added": [{"key": key, "value": new[key]} for key in added],
                    "removed": [{"key": key, "value": old[key]} for key in removed],
                    "changed": [
                        {"key": key, "before": old[key], "after": new[key]} for key in changed
                    ],
                    "now": pa._still_present(
                        table.get("entries") or [], added, removed, changed, new
                    ),
                }
            )
    return changes