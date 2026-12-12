"""演进报告辅助：维护类提交判定。"""


def _is_maintenance(meta: dict, graph: dict) -> bool:
    if meta.get("commit_id") in (graph.get("chore_commit_ids") or []):
        return True
    subject = (meta.get("subject") or "").lower()
    return any(
        token in subject
        for token in (
            "bump version",
            "pre-commit",
            "merge branch",
            "merge pull request",
            "build(deps)",
            "chore:",
            "ci:",
        )
    ) or subject.startswith("merge ")


def _plain_subject(subject: str) -> str:
    text = subject.strip()
    if len(text) > 100:
        return text[:97] + "…"
    return text or "无提交说明"