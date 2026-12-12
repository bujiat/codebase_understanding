"""从 diff/测试证据归纳演进事件（不拿 commit message 当结论）。"""

from __future__ import annotations


def build_deep_events(graph: dict) -> list[dict]:
    events: list[dict] = []
    for item in graph.get("design_changes") or []:
        row = _from_design(item)
        if row:
            events.append(row)
    for raw in graph.get("history_events") or []:
        row = _from_history(raw)
        if row:
            events.append(row)
    events.sort(key=lambda item: item.get("committed_at") or "")
    return _merge_same_area(events)


def _merge_same_area(events: list[dict]) -> list[dict]:
    """同一模块、同类变更尽量合成一条（动机仍未知）。"""
    out: list[dict] = []
    index: dict[tuple[str, str], int] = {}
    for event in events:
        key = (event.get("area") or "", event.get("kind") or "")
        pos = index.get(key)
        if pos is None:
            index[key] = len(out)
            out.append(event)
            continue
        prev = out[pos]
        extra = event.get("commit_id", "")[:12]
        if extra and extra not in (prev.get("commits") or []):
            prev.setdefault("commits", [prev.get("commit_id", "")[:12]]).append(extra)
        if event.get("after") and event["after"] != prev.get("after"):
            prev["after"] = event["after"]
    return out


def _from_design(item: dict) -> dict | None:
    if item.get("status"):
        return None
    added = item.get("added") or []
    changed = item.get("changed") or []
    if added or changed:
        keys = [row["key"] for row in added + changed]
        return _event(
            item,
            kind="架构变更",
            area=item.get("table") or "配置表",
            before="注册表项与当前不同",
            after=f"注册表调整：{', '.join(keys[:5])}",
            impact="可通过配置切换实现类；具体行为取决于实现",
        )
    return None


def _from_history(raw: dict) -> dict | None:
    kind = raw.get("kind")
    if kind == "new_file":
        path = raw.get("path") or ""
        title = _area_from_path(path)
        after = f"新增文件 {path}" if path else "新增文件，路径未知"
        impact = "未知。仅凭新增路径不能判断行为。"
        return _event(
            raw,
            kind="新功能",
            area=title,
            before="无该模块",
            after=after,
            impact=impact,
        )
    if kind == "update":
        paths = raw.get("paths") or []
        shown = "、".join(paths[:5]) or "未知"
        return _event(
            raw,
            kind="文件变更",
            area=_area_from_path(paths[0] if paths else ""),
            before="未知。需要对照父版本才能说明原来的行为。",
            after=f"这些路径有改动：{shown}",
            impact="未知。没有调用关系证据时不推测影响范围。",
        )
    if kind == "tested_change":
        return _from_tested_change(raw)
    return None


def _from_tested_change(raw: dict) -> dict | None:
    checks = raw.get("checks") or []
    source = raw.get("source_path") or ""
    if not raw.get("after") and not checks:
        return None
    return _event(
        raw,
        kind="行为调整",
        area=_area_from_path(source),
        before="未知。父版本行为需要读该提交的历史源码才能说明。",
        after="未知。目标版本行为需要读该提交的源码才能说明。",
        impact="未知。只能确认实现和测试出现在同一次提交，不能据此判断影响范围。",
        test_fact=_one_assert(checks),
    )


def _event(
    raw: dict,
    *,
    kind: str,
    area: str,
    before: str,
    after: str,
    impact: str,
    test_fact: str = "",
    file_hint: str = "",
) -> dict:
    commit_id = raw.get("commit_id") or ""
    source = file_hint or raw.get("source_path") or raw.get("path") or ""
    return {
        "kind": kind,
        "area": area,
        "before": before,
        "after": after,
        "impact": impact,
        "commit_id": commit_id,
        "commits": [commit_id[:12]] if commit_id else [],
        "source_path": source,
        "test_path": raw.get("path") if raw.get("kind") == "tested_change" else "",
        "test_fact": test_fact,
        "committed_at": raw.get("committed_at") or "",
        "motive": "unknown",
    }


def _area_from_path(path: str) -> str:
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    return parts[-2] if len(parts) > 1 else "代码"


def _one_assert(checks: list[str]) -> str:
    for line in checks:
        if "assert" in line:
            text = line.strip()
            return text if len(text) <= 120 else text[:117] + "…"
    return ""