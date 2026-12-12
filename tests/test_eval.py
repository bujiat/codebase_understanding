import json
from pathlib import Path

from codeintel.agent.research import research_execution
from codeintel.observe.evaluate import compare_baseline, write_evaluation
from codeintel.observe.trace import finish_run, note_use, prompt_version, start_run

QUESTION = "系统提示"
BASELINE = Path(__file__).parent / "snapshots" / "eval_grounded.json"
GROUNDED = "一句。\n\n证据 agent.py:2\n结论：已回答"
UNGROUNDED = "一句。\n\n证据 missing.py:9\n结论：已回答"


def _run(tmp_path: Path, monkeypatch, task: str, answer: str, mode: str) -> dict:
    monkeypatch.setenv("CODEINTEL_TRACE", "on")
    monkeypatch.setenv("CODEINTEL_TRACE_CONTENT", mode)
    start_run("analyze-project", "repo", root=tmp_path)
    try:
        found = research_execution(
            ".",
            task,
            question=QUESTION,
            complete_fn=lambda messages, tools: {"role": "assistant", "content": answer},
            max_turns=1,
        )
        assert found["ok"] is True
        note_use(name="description", kept=True, reason="", used_text=answer)
    finally:
        directory = Path(finish_run("ok"))
    return write_evaluation(directory, "grounded_citation")


def test_grounded_case_matches_baseline(tmp_path: Path, monkeypatch) -> None:
    before = BASELINE.read_text(encoding="utf-8")
    evaluation = _run(tmp_path, monkeypatch, "看 agent.py:2 的 run", GROUNDED, "full")
    assert evaluation["run_id"]
    assert evaluation["provider"] == "injected"
    assert evaluation["model"] == ""
    assert evaluation["prompt_version"] == prompt_version([{"role": "system", "content": QUESTION}])
    assert compare_baseline(evaluation, json.loads(before)) == ""
    assert BASELINE.read_text(encoding="utf-8") == before
    record = json.loads((tmp_path / evaluation["run_id"] / "evaluation.json").read_text(encoding="utf-8"))
    run = json.loads((tmp_path / evaluation["run_id"] / "run.json").read_text(encoding="utf-8"))
    assert record["run_id"] == evaluation["run_id"]
    assert run["evaluation"] == "evaluation.json"
    scored = [{"name": item["name"], "status": item["status"]} for item in record["checks"]]
    assert "一句。" not in json.dumps(scored, ensure_ascii=False)


def test_ungrounded_citation_diffs_without_rewriting_baseline(tmp_path: Path, monkeypatch) -> None:
    before = BASELINE.read_bytes()
    evaluation = _run(tmp_path, monkeypatch, "没有位置", UNGROUNDED, "full")
    diff = compare_baseline(evaluation, json.loads(before))
    assert "evidence_in_context" in diff
    assert "fail" in diff
    evidence = next(item for item in evaluation["checks"] if item["name"] == "evidence_in_context")
    assert evidence["status"] == "fail"
    assert "missing.py:9" in evidence["missing"]
    truth = next(item for item in evaluation["checks"] if item["name"] == "factual_truth")
    assert truth["status"] == "unavailable"
    assert BASELINE.read_bytes() == before


def test_summary_cannot_prove_evidence(tmp_path: Path, monkeypatch) -> None:
    evaluation = _run(tmp_path, monkeypatch, "看 agent.py:2 的 run", GROUNDED, "summary")
    evidence = next(item for item in evaluation["checks"] if item["name"] == "evidence_in_context")
    task = next(item for item in evaluation["checks"] if item["name"] == "context_has_task")
    assert evidence["status"] == "unavailable"
    assert task["status"] == "unavailable"
    assert evaluation["prompt_version"] == prompt_version([{"role": "system", "content": QUESTION}])
