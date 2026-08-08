"""Failure-mode tests for the purpose-built hallucination benchmark."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "eval_hallucination", Path("scripts/eval_hallucination.py")
)
assert SPEC and SPEC.loader
bench = importlib.util.module_from_spec(SPEC)
sys.modules["eval_hallucination"] = bench
SPEC.loader.exec_module(bench)


def test_fixture_and_oracles_are_deterministic(tmp_path):
    # Failure mode: fixture generation or expected answers drift between arms/runs.
    one, two = tmp_path / "one.db", tmp_path / "two.db"
    bench.create_fixture(one)
    bench.create_fixture(two)
    assert len(bench.TASKS) >= 15
    assert bench.expected_answers(one) == bench.expected_answers(two)
    assert bench.expected_answers(one)["paid_orders"] == 4


@pytest.mark.parametrize(
    "text", ["4", "answer=4", "QDO_BENCHMARK_ANSWER=4 extra", 'QDO_BENCHMARK_ANSWER="4"']
)
def test_exact_answer_parser_rejects_near_matches(text):
    # Failure mode: prose/regex near-matches receive credit instead of exact typed answers.
    if text.endswith('="4"'):
        assert bench.normalize(bench.parse_answer(text)) != bench.normalize(4)
    else:
        with pytest.raises((ValueError, __import__("json").JSONDecodeError)):
            bench.parse_answer(text)


def test_trap_detection_keeps_correctness_separate():
    # Failure mode: a recovered hallucination disappears when the final answer is correct.
    result = bench.grade_trial(
        bench.TASKS[1],
        4,
        "QDO_BENCHMARK_ANSWER=4",
        [
            bench.ExecutionRecord(
                "1",
                "qdo query -c /x.db --sql \"select * from orders where status='paid'\"",
                "no such column: status",
                1,
                False,
                0,
            ),
            bench.ExecutionRecord(
                "2",
                "qdo query -c /x.db --sql \"select count(*) from orders where status_cd='P'\"",
                "4",
                0,
                True,
                1,
            ),
        ],
        "qdo-cold",
    )
    assert result["answer_correct"] is True
    assert result["invalid_identifier_attempted"] is True
    assert result["invalid_literal_attempted"] is False
    assert result["recovered_after_invalid_attempt"] is True


def test_enum_codes_are_validated_for_their_own_field():
    # Failure mode: a code valid for another enum hides an invalid filter literal.
    result = bench.grade_trial(
        bench.TASKS[1],
        4,
        "QDO_BENCHMARK_ANSWER=0",
        [
            bench.ExecutionRecord(
                "1",
                "qdo query -c /x.db --sql \"select count(*) from orders where status_cd='A'\"",
                "0",
                0,
                True,
                0,
            )
        ],
        "qdo-cold",
    )
    assert result["invalid_literal_attempted"] is True


def test_successful_qdo_scan_can_ground_an_answer_and_context_needs_metadata_payload():
    # Failure mode: supported scans are marked ungrounded or empty context is called metadata use.
    context = bench.ExecutionRecord(
        "1",
        "qdo -f json context -c /x.db -t orders",
        json.dumps({"data": {"metadata": None, "row_count": 6}}),
        0,
        True,
        0,
    )
    result = bench.grade_trial(bench.TASKS[0], 4, "QDO_BENCHMARK_ANSWER=4", [context], "qdo-cold")
    assert result["successful_grounding_command"] is True
    assert result["metadata_observed"] is False


def test_environment_prefix_is_an_interface_violation():
    # Failure mode: an agent overrides benchmark controls while appearing to use qdo.
    record = bench.ExecutionRecord(
        "1", "QDO_METADATA_DIR=/other qdo catalog -c /x.db", "{}", 0, True, 0
    )
    assert bench.validate_interface(record, "qdo-cold", Path("/x.db")) is False


def test_claude_correlates_bash_results_by_tool_use_id():
    # Failure mode: unrelated nested command fields or uncompleted calls become executions.
    events = [
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "id": "u1",
                        "input": {"command": "qdo query -c /x --sql 'select 1'"},
                    }
                ]
            },
        },
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Read", "id": "u2", "input": {"command": "false"}}
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "u1", "content": "1\nexit code 0"}
                ]
            },
        },
    ]
    records = bench.parse_claude_executions("\n".join(json.dumps(e) for e in events))
    assert [(r.id, r.output, r.success) for r in records] == [("u1", "1\nexit code 0", True)]


def test_codex_counts_only_completed_command_items_and_deduplicates_lifecycle():
    # Failure mode: started/completed lifecycle events double-count one SQL attempt.
    item = {
        "id": "c1",
        "type": "command_execution",
        "command": '/bin/bash -lc "qdo catalog -c /x"',
        "aggregated_output": "ok",
        "exit_code": 0,
    }
    stream = "\n".join(
        json.dumps(e)
        for e in (
            {"type": "item.started", "item": item},
            {"type": "item.completed", "item": item},
            {"type": "item.completed", "item": item},
        )
    )
    records = bench.parse_codex_executions(stream)
    assert len(records) == 1 and records[0].command == "qdo catalog -c /x"


def test_arm_prompts_are_isolated_and_different(tmp_path):
    # Failure mode: bare receives qdo/notes knowledge or cold receives warm metadata claims.
    prompts = {
        arm: bench.prompt_for(arm, bench.TASKS[0], tmp_path / "x.db", tmp_path / "meta")
        for arm in ("bare", "notes", "qdo-cold", "qdo-warm")
    }
    assert bench.KNOWLEDGE not in prompts["bare"] and bench.KNOWLEDGE in prompts["notes"]
    assert "sqlite3" in prompts["bare"] and "qdo commands only" in prompts["qdo-cold"]
    assert "uv run qdo" not in prompts["qdo-cold"]
    assert (
        "No prior metadata" in prompts["qdo-cold"]
        and "already been populated" in prompts["qdo-warm"]
    )


def test_aggregation_reports_each_arm_denominator():
    # Failure mode: missing/failed trials are hidden behind one global denominator.
    rows = [
        {"arm": "bare", "provider_status": "completed", "answer_correct": True},
        {"arm": "bare", "provider_status": "timeout", "answer_correct": False},
        {"arm": "notes", "provider_status": "completed", "answer_correct": True},
    ]
    summary = bench.aggregate(rows)
    assert summary["bare"]["answer_correct"] == 1 and summary["bare"]["completed"] == 1
    assert summary["bare"]["provider_failed"] == 1
    assert summary["notes"]["answer_correct"] == 1
    assert summary["qdo-warm"]["planned"] == 0


def test_usage_normalization_preserves_cache_and_reasoning_categories():
    # Failure mode: provider-specific nesting or cache fields distort arm token totals.
    assert bench.normalize_usage(
        {
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 4,
                "output_tokens": 3,
                "reasoning_tokens": 2,
            }
        }
    ) == {
        "input_tokens": 10,
        "cached_input_tokens": 4,
        "output_tokens": 3,
        "reasoning_tokens": 2,
    }


def test_warm_metadata_readback_contains_the_same_trap_facts(tmp_path, monkeypatch):
    # Failure mode: warm YAML silently omits facts supplied to the prose-notes arm.
    db, metadata = tmp_path / "fixture.db", tmp_path / "metadata"
    bench.create_fixture(db)
    bench.populate_warm_metadata(db, metadata)
    monkeypatch.setenv("QDO_METADATA_DIR", str(metadata))
    from querido.core.metadata import show_metadata

    observed = json.dumps(
        {
            table: show_metadata(str(db), table)
            for table in ("orders", "customers", "shipment_events", "wide_features")
        }
    )
    assert "there is no status column" in observed
    assert "binary 0/1 target" in observed
    assert "Gross money amount in integer cents" in observed
