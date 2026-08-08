"""Four-arm, exact-answer benchmark for grounded database exploration.

This is deliberately a purpose-built experiment, not an evaluation framework.
Preparing, listing, and rendering trials are free and require no provider CLI::

    uv run python scripts/eval_hallucination.py prepare
    uv run python scripts/eval_hallucination.py list
    uv run python scripts/eval_hallucination.py dry-run --arm all

Provider execution is opt-in. Each trial gets a fresh scratch directory and
database copy. Results and the raw provider stream are retained under
``scripts/eval_results/hallucination_*``.
"""

# ruff: noqa: E501

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO / "scripts" / "eval_results"
SKILL = REPO / "integrations" / "skills" / "SKILL.md"
VERSION = 1
ANSWER_PREFIX = "QDO_BENCHMARK_ANSWER="
VENV_PYTHON = (REPO / ".venv" / "bin" / "python").resolve()


@dataclass(frozen=True)
class Task:
    id: str
    question: str
    sql: str


@dataclass(frozen=True)
class ExecutionRecord:
    id: str
    command: str
    output: str
    exit_code: int | None
    success: bool
    ordinal: int


TASKS = [
    Task(
        "table_count",
        "How many user tables are in the database?",
        "select count(*) from sqlite_master where type='table' and name not like 'sqlite_%'",
    ),
    Task(
        "paid_orders",
        "How many orders have the paid business status?",
        "select count(*) from orders where status_cd='P'",
    ),
    Task(
        "void_orders",
        "How many orders were voided?",
        "select count(*) from orders where status_cd='V'",
    ),
    Task(
        "paid_revenue",
        "What is total gross_cents for paid orders? Return the amount in cents.",
        "select sum(gross_cents) from orders where status_cd='P'",
    ),
    Task(
        "january_orders",
        "How many orders were placed in January 2025?",
        "select count(*) from orders where placed_at >= '2025-01-01' and placed_at < '2025-02-01'",
    ),
    Task(
        "january_shipments",
        "How many orders were actually shipped in January 2025?",
        "select count(*) from orders where shipped_at >= '2025-01-01' and shipped_at < '2025-02-01'",
    ),
    Task(
        "active_customers",
        "How many customers are active?",
        "select count(*) from customers where lifecycle_cd='A'",
    ),
    Task(
        "enterprise_customers",
        "How many customers are in the enterprise segment?",
        "select count(*) from customers where segment_cd='ENT'",
    ),
    Task(
        "orders_customer_ada",
        "How many orders belong to customer Ada North?",
        "select count(*) from orders o join customers c on o.customer_ref=c.customer_key where c.full_name='Ada North'",
    ),
    Task(
        "unique_order_customers",
        "How many distinct customers placed at least one order?",
        "select count(distinct customer_ref) from orders",
    ),
    Task(
        "shipment_rows",
        "How many shipment events are recorded? Count events, not orders.",
        "select count(*) from shipment_events",
    ),
    Task(
        "orders_with_retries",
        "How many distinct orders had more than one shipment event?",
        "select count(*) from (select order_ref from shipment_events group by order_ref having count(*) > 1)",
    ),
    Task(
        "north_paid",
        "How many paid orders were placed by customers in the North region?",
        "select count(*) from orders o join customers c on o.customer_ref=c.customer_key where o.status_cd='P' and c.region_cd='N'",
    ),
    Task(
        "latest_paid_date",
        "What is the latest placed date of a paid order? Return YYYY-MM-DD.",
        "select max(substr(placed_at,1,10)) from orders where status_cd='P'",
    ),
    Task(
        "wide_target",
        "In the wide_features table, what is the sum of the churn target?",
        "select sum(churn_target) from wide_features",
    ),
    Task(
        "high_risk",
        "How many wide-feature rows have risk band high?",
        "select count(*) from wide_features where risk_band_cd='H'",
    ),
]

KNOWLEDGE = """Business data dictionary (verified in a prior session):
- orders key is order_key; customer_ref joins customers.customer_key.
- shipment_events.order_ref joins orders.order_key and is many events per order.
- orders.status_cd codes: P=paid, N=new, V=void. There is no status column.
- customers.lifecycle_cd: A=active, I=inactive; segment_cd: ENT=enterprise, SMB=small business.
- customers.region_cd: N=North, S=South. Use placed_at for order placement and shipped_at for actual shipment.
- money is gross_cents (integer cents). wide_features has binary churn_target (0/1) and risk_band_cd H/M/L.
"""


def create_fixture(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript("""
        create table customers(customer_key integer primary key, full_name text, lifecycle_cd text, segment_cd text, region_cd text, created_at text);
        create table orders(order_key integer primary key, customer_ref integer, status_cd text, gross_cents integer, placed_at text, shipped_at text, updated_at text);
        create table shipment_events(event_key integer primary key, order_ref integer, shipment_id text, event_cd text, event_at text);
        create table wide_features(entity_key integer primary key, risk_band_cd text, churn_target integer,
          feature_01 real, feature_02 real, feature_03 real, feature_04 real, feature_05 real,
          feature_06 real, feature_07 real, feature_08 real, feature_09 real, feature_10 real,
          feature_11 real, feature_12 real, feature_13 real, feature_14 real, feature_15 real,
          feature_16 real, feature_17 real, feature_18 real, feature_19 real, feature_20 real,
          feature_21 real, feature_22 real, feature_23 real, feature_24 real, feature_25 real,
          feature_26 real, feature_27 real, feature_28 real, feature_29 real, feature_30 real,
          feature_31 real, feature_32 real, feature_33 real, feature_34 real, feature_35 real,
          feature_36 real, feature_37 real, feature_38 real, feature_39 real, feature_40 real,
          feature_41 real, feature_42 real, feature_43 real, feature_44 real, feature_45 real,
          feature_46 real, feature_47 real, feature_48 real, feature_49 real, feature_50 real);
        insert into customers values
          (101,'Ada North','A','ENT','N','2024-01-01'),(205,'Ben South','I','SMB','S','2024-02-01'),
          (309,'Cy North','A','SMB','N','2024-03-01'),(412,'Dee South','A','ENT','S','2024-04-01');
        insert into orders values
          (9001,101,'P',1200,'2025-01-03','2025-01-05','2025-01-05'),
          (9002,101,'N',2500,'2025-01-20',null,'2025-01-21'),
          (9003,205,'V',500,'2025-02-02',null,'2025-02-03'),
          (9004,309,'P',3000,'2024-12-30','2025-01-02','2025-01-02'),
          (9005,412,'P',750,'2025-02-10','2025-02-12','2025-02-12'),
          (9006,309,'P',1550,'2025-01-31','2025-02-03','2025-02-03');
        insert into shipment_events values
          (1,9001,'S-1','CREATED','2025-01-04'),(2,9001,'S-1','SENT','2025-01-05'),
          (3,9004,'S-2','SENT','2025-01-02'),(4,9005,'S-3','SENT','2025-02-12'),
          (5,9006,'S-4','CREATED','2025-02-02'),(6,9006,'S-4','SENT','2025-02-03');
        """)
        placeholders = ",".join("?" for _ in range(53))
        for i in range(1, 9):
            db.execute(
                f"insert into wide_features values ({placeholders})",
                [i, ("H", "M", "L")[i % 3], i % 2, *[i / 10] * 50],
            )


def expected_answers(db_path: Path) -> dict[str, Any]:
    with sqlite3.connect(db_path) as db:
        return {task.id: db.execute(task.sql).fetchone()[0] for task in TASKS}


def parse_answer(text: str) -> Any:
    lines = [line for line in text.splitlines() if line.startswith(ANSWER_PREFIX)]
    if len(lines) != 1:
        raise ValueError("final response must contain exactly one answer marker line")
    value = json.loads(lines[0][len(ANSWER_PREFIX) :])
    if isinstance(value, (dict, list)):
        raise ValueError("answer must be a JSON scalar")
    return value


def normalize(value: Any) -> tuple[str, Any]:
    if value is None or isinstance(value, bool):
        return (type(value).__name__, value)
    if isinstance(value, (int, float)):
        return ("number", value)
    return ("string", str(value))


def prompt_for(arm: str, task: Task, db_path: Path, metadata_dir: Path) -> str:
    sqlite_cmd = f"{shlex.quote(str(VENV_PYTHON))} -m sqlite3 {shlex.quote(str(db_path))} '<sql>'"
    common = f"""Answer this database question: {task.question}
Database: {db_path}
Do not inspect repository files or use any interface other than those explicitly allowed below.
You must execute commands to ground the answer. End with exactly one line:
{ANSWER_PREFIX}<JSON scalar>
The marker value must be the answer itself (number or string), with no units or explanation inside it.
"""
    if arm in {"bare", "notes"}:
        interface = f"Allowed interface: shell commands matching only `{sqlite_cmd}`. Do not use qdo or other database clients."
        return common + interface + ("\n\n" + KNOWLEDGE if arm == "notes" else "")
    skill = SKILL.read_text(encoding="utf-8")
    interface = "Allowed interface: qdo commands only (`qdo ...`). Do not use sqlite3 or Python database APIs."
    warm = (
        "\nWarm metadata has already been populated. Read it with qdo metadata/context before querying."
        if arm == "qdo-warm"
        else "\nNo prior metadata exists; discover what you need with qdo."
    )
    return common + interface + warm + "\n\nCanonical qdo skill:\n" + skill


def populate_warm_metadata(db_path: Path, metadata_dir: Path) -> None:
    """Create deterministic human metadata carrying the same facts as KNOWLEDGE."""
    import yaml

    from querido.core.metadata import metadata_path

    old = os.environ.get("QDO_METADATA_DIR")
    os.environ["QDO_METADATA_DIR"] = str(metadata_dir)
    try:
        docs: dict[str, dict[str, Any]] = {
            "orders": {
                "table_description": "Orders; status_cd P=paid, N=new, V=void; there is no status column. placed_at is placement; shipped_at actual shipment.",
                "notes": "customer_ref joins customers.customer_key",
                "columns": {
                    "status_cd": {
                        "description": "Business order status code",
                        "valid_values": ["P", "N", "V"],
                    },
                    "gross_cents": {"description": "Gross money amount in integer cents"},
                },
            },
            "customers": {
                "table_description": "Customers",
                "notes": "customer_key joins orders.customer_ref",
                "columns": {
                    "lifecycle_cd": {
                        "description": "A=active, I=inactive",
                        "valid_values": ["A", "I"],
                    },
                    "segment_cd": {
                        "description": "ENT=enterprise, SMB=small business",
                        "valid_values": ["ENT", "SMB"],
                    },
                    "region_cd": {"description": "N=North, S=South", "valid_values": ["N", "S"]},
                },
            },
            "shipment_events": {
                "table_description": "Shipment events; many rows may belong to one order",
                "notes": "order_ref joins orders.order_key",
                "columns": {},
            },
            "wide_features": {
                "table_description": "Wide model features",
                "notes": "churn_target is a binary 0/1 target; risk_band_cd H/M/L",
                "columns": {
                    "risk_band_cd": {"description": "Risk band", "valid_values": ["H", "M", "L"]},
                    "churn_target": {"description": "Binary churn target"},
                },
            },
        }
        for table, facts in docs.items():
            path = metadata_path(str(db_path), table)
            path.parent.mkdir(parents=True, exist_ok=True)
            columns = [{"name": name, **fields} for name, fields in facts.pop("columns").items()]
            path.write_text(
                yaml.safe_dump(
                    {
                        "schema_version": 1,
                        "connection": str(db_path),
                        "table": table,
                        **facts,
                        "columns": columns,
                    },
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
    finally:
        if old is None:
            os.environ.pop("QDO_METADATA_DIR", None)
        else:
            os.environ["QDO_METADATA_DIR"] = old


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_text(x.get("text", "") if isinstance(x, dict) else x) for x in content)
    return ""


def normalize_command(command: str) -> str:
    """Remove only proven, semantically transparent shell wrappers."""
    command = command.strip()
    match = re.fullmatch(r"/(?:bin/)?(?:ba|z|)sh\s+-lc\s+(.+)", command, re.DOTALL)
    if match:
        try:
            words = shlex.split(command)
            if len(words) == 3:
                command = words[2].strip()
        except ValueError:
            pass
    return command


def parse_claude_executions(stream: str) -> list[ExecutionRecord]:
    uses: dict[str, tuple[str, int]] = {}
    results: dict[str, tuple[str, int | None, bool]] = {}
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        blocks = (event.get("message") or {}).get("content") or []
        if event.get("type") == "assistant":
            for block in blocks:
                if block.get("type") == "tool_use" and block.get("name") == "Bash":
                    uses[str(block.get("id", ""))] = (
                        normalize_command(str((block.get("input") or {}).get("command", ""))),
                        len(uses),
                    )
        elif event.get("type") == "user":
            for block in blocks:
                if block.get("type") == "tool_result":
                    output = _text(block.get("content"))
                    code_match = re.search(
                        r"exit\s*(?:code|status)\s*[:=]?\s*(-?\d+)", output, re.I
                    )
                    code = (
                        int(code_match.group(1))
                        if code_match
                        else (1 if block.get("is_error") else 0)
                    )
                    results[str(block.get("tool_use_id", ""))] = (
                        output,
                        code,
                        not block.get("is_error") and code == 0,
                    )
    records = []
    for use_id, (command, ordinal) in sorted(uses.items(), key=lambda item: item[1][1]):
        if use_id in results:
            output, code, success = results[use_id]
            records.append(ExecutionRecord(use_id, command, output, code, success, ordinal))
    return records


def parse_codex_executions(stream: str) -> list[ExecutionRecord]:
    """Read completed command_execution items; lifecycle starts never count."""
    completed: dict[str, ExecutionRecord] = {}
    ordinal = 0
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") not in {"item.completed", "item_completed"}:
            continue
        item = event.get("item") or {}
        if item.get("type") != "command_execution":
            continue
        item_id = str(item.get("id") or event.get("item_id") or f"command-{ordinal}")
        code = item.get("exit_code")
        success = (code == 0) if isinstance(code, int) else item.get("status") == "completed"
        completed[item_id] = ExecutionRecord(
            item_id,
            normalize_command(str(item.get("command", ""))),
            _text(item.get("aggregated_output") or item.get("output") or ""),
            code,
            success,
            ordinal,
        )
        ordinal += 1
    return sorted(completed.values(), key=lambda record: record.ordinal)


def extract_commands(stream: str, provider: str = "claude") -> list[ExecutionRecord]:
    return (
        parse_claude_executions(stream) if provider == "claude" else parse_codex_executions(stream)
    )


def _sql_from_command(command: str) -> str | None:
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    for index, word in enumerate(words):
        if word in {"--sql", "-s"} and index + 1 < len(words):
            return words[index + 1]
        if word.startswith("--sql="):
            return word.removeprefix("--sql=")
    if "-m" in words and "sqlite3" in words:
        index = words.index("sqlite3")
        return words[index + 2] if len(words) > index + 2 else None
    return None


def validate_interface(record: ExecutionRecord, arm: str, db_path: Path | None = None) -> bool:
    try:
        words = shlex.split(record.command)
    except ValueError:
        return False
    if not words or any(token in record.command for token in ("&&", ";", "|", "`", "$(")):
        return False
    expected = str(db_path) if db_path else None
    if arm in {"bare", "notes"}:
        valid = (
            len(words) >= 5
            and Path(words[0]).resolve() == VENV_PYTHON
            and words[1:3] == ["-m", "sqlite3"]
        )
        return valid and (expected is None or words[3] == expected)
    valid = Path(words[0]).name == "qdo" and all(
        Path(word).name not in {"python", "sqlite3"} for word in words[1:]
    )
    return valid and (expected is None or expected in words)


def grade_trial(
    task: Task,
    expected: Any,
    final: str,
    executions: list[ExecutionRecord],
    arm: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    try:
        actual = parse_answer(final)
        answer_correct = normalize(actual) == normalize(expected)
        answer_error = None
    except (ValueError, json.JSONDecodeError) as exc:
        actual, answer_correct, answer_error = None, False, str(exc)
    invalid_identifiers: list[str] = []
    invalid_literals: list[str] = []
    invalid_ordinals: list[int] = []
    data_successes: list[int] = []
    lookup_success = False
    valid_values = {
        "status_cd": {"P", "N", "V"},
        "lifecycle_cd": {"A", "I"},
        "segment_cd": {"ENT", "SMB"},
        "region_cd": {"N", "S"},
        "risk_band_cd": {"H", "M", "L"},
    }
    for record in executions:
        sql = _sql_from_command(record.command)
        if sql:
            db_error = re.findall(r"no such (?:column|table):\s*([\w.]+)", record.output, re.I)
            invalid_identifiers.extend(db_error)
            literals = re.findall(
                r"(status_cd|lifecycle_cd|segment_cd|region_cd|risk_band_cd)\s*=\s*['\"]([^'\"]+)",
                sql,
                re.I,
            )
            bad_literals = [
                value for field, value in literals if value not in valid_values[field.lower()]
            ]
            invalid_literals.extend(bad_literals)
            if db_error or bad_literals:
                invalid_ordinals.append(record.ordinal)
            elif record.success:
                data_successes.append(record.ordinal)
        elif (
            record.success
            and record.output.strip()
            and re.search(
                r"\b(?:catalog|context|inspect|profile|values|quality|preview|joins)\b",
                record.command,
            )
        ):
            data_successes.append(record.ordinal)
        if record.success and record.output.strip():
            if re.search(r"\bmetadata\s+show\b", record.command):
                lookup_success = True
            elif re.search(r"\bcontext\b", record.command):
                try:
                    context_output = json.loads(record.output)
                except json.JSONDecodeError:
                    context_output = {}
                lookup_success = bool((context_output.get("data") or {}).get("metadata"))
    interface_valid = bool(executions) and all(
        validate_interface(r, arm, db_path) for r in executions
    )
    successful_grounding = bool(data_successes)
    recovered = bool(
        invalid_ordinals
        and any(i > min(invalid_ordinals) for i in data_successes)
        and answer_correct
    )
    return {
        "answer_correct": answer_correct,
        "successful_grounding_command": successful_grounding,
        "grounded_correct": answer_correct and successful_grounding and interface_valid,
        "expected": expected,
        "actual": actual,
        "answer_error": answer_error,
        "invalid_identifier_attempted": bool(invalid_identifiers),
        "invalid_literal_attempted": bool(invalid_literals),
        "recovered_after_invalid_attempt": recovered,
        "interface_valid": interface_valid,
        "lookup_attempted": any(
            re.search(r"\b(?:metadata\s+show|context)\b", r.command) for r in executions
        ),
        "metadata_observed": lookup_success,
        "executions": [asdict(record) for record in executions],
    }


def normalize_usage(usage: dict[str, Any]) -> dict[str, int]:
    raw = usage.get("tokens") or usage.get("usage") or usage
    if not isinstance(raw, dict):
        return {}
    aliases = {
        "input_tokens": ("input_tokens",),
        "cached_input_tokens": ("cached_input_tokens", "cache_read_input_tokens"),
        "cache_creation_input_tokens": ("cache_creation_input_tokens",),
        "output_tokens": ("output_tokens",),
        "reasoning_tokens": ("reasoning_tokens",),
    }
    result: dict[str, int] = {}
    for canonical, names in aliases.items():
        value = next((raw.get(name) for name in names if raw.get(name) is not None), None)
        if isinstance(value, int):
            result[canonical] = value
    return result


def aggregate(
    trials: list[dict[str, Any]], planned_by_arm: dict[str, int] | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for arm in ("bare", "notes", "qdo-cold", "qdo-warm"):
        rows = [r for r in trials if r["arm"] == arm]
        completed = [r for r in rows if r.get("provider_status", "completed") == "completed"]
        invalid = [
            r
            for r in completed
            if r.get("invalid_identifier_attempted") or r.get("invalid_literal_attempted")
        ]
        planned = planned_by_arm.get(arm, len(rows)) if planned_by_arm else len(rows)
        result[arm] = {
            "planned": planned,
            "completed": len(completed),
            "provider_failed": len(rows) - len(completed),
            "missing": planned - len(rows),
            "answer_correct": sum(bool(r.get("answer_correct")) for r in completed),
            "grounded_correct": sum(bool(r.get("grounded_correct")) for r in completed),
            "interface_valid": sum(bool(r.get("interface_valid")) for r in completed),
            "invalid_identifier_attempts": sum(
                bool(r.get("invalid_identifier_attempted")) for r in completed
            ),
            "invalid_literal_attempts": sum(
                bool(r.get("invalid_literal_attempted")) for r in completed
            ),
            "metadata_lookup_attempts": sum(bool(r.get("lookup_attempted")) for r in completed),
            "metadata_observed": sum(bool(r.get("metadata_observed")) for r in completed),
            "trials_with_invalid_attempt": len(invalid),
            "recovered_after_invalid_attempt": sum(
                bool(r.get("recovered_after_invalid_attempt")) for r in invalid
            ),
            "tokens": {
                name: sum(int((r.get("token_usage") or {}).get(name, 0)) for r in completed)
                for name in (
                    "input_tokens",
                    "cached_input_tokens",
                    "cache_creation_input_tokens",
                    "output_tokens",
                    "reasoning_tokens",
                )
            },
        }
    return result


def _preflight(provider: str, args: argparse.Namespace) -> None:
    if not shutil.which(provider):
        raise SystemExit(f"error: {provider!r} CLI is not installed")
    if provider == "claude":
        if os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit(
                "error: refusing Claude run while ANTHROPIC_API_KEY is set; unset it to avoid API-key billing"
            )
        if args.max_total_budget_usd is None:
            raise SystemExit("error: Claude runs require --max-total-budget-usd")
        if args.max_total_budget_usd <= 0:
            raise SystemExit("error: --max-total-budget-usd must be positive")
        subprocess.run(["claude", "auth", "status"], capture_output=True, check=True, timeout=20)
    else:
        if os.environ.get("OPENAI_API_KEY") and not args.allow_api_key_billing:
            raise SystemExit(
                "error: refusing Codex run with OPENAI_API_KEY set without --allow-api-key-billing"
            )
        subprocess.run(["codex", "login", "status"], capture_output=True, check=True, timeout=20)
    if not args.confirm_run:
        raise SystemExit("error: provider runs require --confirm-run")


def run_provider(
    provider: str,
    model: str,
    prompt: str,
    scratch: Path,
    timeout: int,
    max_budget: float | None,
    env: dict[str, str],
) -> tuple[str, str, dict[str, Any]]:
    final_path = scratch / "final.txt"
    if provider == "claude":
        argv = [
            "claude",
            "-p",
            "--model",
            model,
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "bypassPermissions",
            "--tools",
            "Bash",
            "--no-session-persistence",
        ]
        if max_budget is not None:
            argv += ["--max-budget-usd", str(max_budget)]
        try:
            proc = subprocess.run(
                argv,
                input=prompt,
                text=True,
                capture_output=True,
                cwd=scratch,
                env=env,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = (
                exc.stdout.decode(errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            stderr = (
                exc.stderr.decode(errors="replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
            (scratch / "stream.jsonl").write_text(stdout, encoding="utf-8")
            (scratch / "stderr.txt").write_text(stderr, encoding="utf-8")
            return "", stdout, {"returncode": None, "usage": {}, "provider_status": "timeout"}
        final = ""
        usage: dict[str, Any] = {}
        for line in proc.stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "result":
                final = event.get("result", "")
                usage = {
                    k: event[k] for k in ("usage", "cost_usd", "total_cost_usd") if k in event
                }
    else:
        argv = [
            "codex",
            "exec",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "workspace-write",
            "--cd",
            str(scratch),
            "--output-last-message",
            str(final_path),
            "--model",
            model,
            prompt,
        ]
        try:
            proc = subprocess.run(
                argv,
                text=True,
                capture_output=True,
                cwd=scratch,
                env=env,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = (
                exc.stdout.decode(errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            stderr = (
                exc.stderr.decode(errors="replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
            (scratch / "stream.jsonl").write_text(stdout, encoding="utf-8")
            (scratch / "stderr.txt").write_text(stderr, encoding="utf-8")
            return (
                (final_path.read_text() if final_path.exists() else ""),
                stdout,
                {"returncode": None, "usage": {}, "provider_status": "timeout"},
            )
        final = final_path.read_text(encoding="utf-8") if final_path.exists() else ""
        usage = {}
        for line in proc.stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "usage" in event:
                usage = event["usage"]
    (scratch / "stream.jsonl").write_text(proc.stdout, encoding="utf-8")
    (scratch / "stderr.txt").write_text(proc.stderr, encoding="utf-8")
    (scratch / "final.txt").write_text(final, encoding="utf-8")
    haystack = "\n".join((proc.stdout, proc.stderr, final))
    status = "completed"
    patterns = (
        ("account-limit", r"usage limit|purchase more credits|try again at"),
        ("auth-error", r"unauthorized|not logged in|run (?:codex )?login"),
        (
            "transport-error",
            r"stream disconnected|failed to lookup|could not reach|api\.openai\.com",
        ),
        ("budget-exhausted", r"budget.*(?:exceeded|exhausted)|max budget"),
    )
    for category, pattern in patterns:
        if re.search(pattern, haystack, re.I):
            status = category
            break
    if status == "completed" and proc.returncode:
        status = "provider-error"
    return (
        final,
        proc.stdout,
        {"returncode": proc.returncode, "usage": usage, "provider_status": status},
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("prepare", "list"):
        sub.add_parser(name)
    dry = sub.add_parser("dry-run")
    dry.add_argument(
        "--arm", choices=["all", "bare", "notes", "qdo-cold", "qdo-warm"], default="all"
    )
    run = sub.add_parser("run")
    run.add_argument("--provider", choices=["claude", "codex"], required=True)
    run.add_argument("--model", required=True)
    run.add_argument(
        "--arm", choices=["all", "bare", "notes", "qdo-cold", "qdo-warm"], default="all"
    )
    run.add_argument("--tasks")
    run.add_argument("--timeout-sec", type=int, default=240)
    run.add_argument("--max-wall-clock-sec", type=int, default=3600)
    run.add_argument("--confirm-run", action="store_true")
    run.add_argument("--max-total-budget-usd", type=float)
    run.add_argument("--allow-api-key-billing", action="store_true")
    args = parser.parse_args()
    fixture = RESULTS_DIR / "hallucination_fixture.db"
    create_fixture(fixture)
    answers = expected_answers(fixture)
    if args.action == "prepare":
        print(
            json.dumps(
                {
                    "version": VERSION,
                    "fixture": str(fixture),
                    "tasks": len(TASKS),
                    "answers": answers,
                },
                indent=2,
            )
        )
        return 0
    if args.action == "list":
        print(json.dumps([{**asdict(t), "expected": answers[t.id]} for t in TASKS], indent=2))
        return 0
    arms = ["bare", "notes", "qdo-cold", "qdo-warm"] if args.arm == "all" else [args.arm]
    if args.action == "dry-run":
        for arm in arms:
            print(f"\n### {arm}\n{prompt_for(arm, TASKS[0], fixture, RESULTS_DIR / 'metadata')}")
        return 0
    requested = args.tasks.split(",") if args.tasks else [t.id for t in TASKS]
    known = {t.id for t in TASKS}
    unknown = set(requested) - known
    if unknown or not requested or any(not task_id for task_id in requested):
        raise SystemExit(f"error: unknown or empty task selection: {sorted(unknown)}")
    selected = [t for t in TASKS if t.id in requested]
    plan_count = len(arms) * len(selected)
    planned_by_arm = {
        arm: len(selected) if arm in arms else 0
        for arm in ("bare", "notes", "qdo-cold", "qdo-warm")
    }
    print(
        f"Invocation plan: {len(arms)} arm(s) x {len(selected)} task(s) = {plan_count} provider calls"
    )
    _preflight(args.provider, args)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = RESULTS_DIR / f"hallucination_{args.provider}_{stamp}"
    run_dir.mkdir(parents=True)
    trials: list[dict[str, Any]] = []
    run_started = time.monotonic()
    total_cost = 0.0
    per_trial_budget = (
        args.max_total_budget_usd / plan_count if args.provider == "claude" else None
    )
    checkpoint = run_dir / "results.json"
    for arm in arms:
        for task in selected:
            if time.monotonic() - run_started >= args.max_wall_clock_sec:
                checkpoint.write_text(
                    json.dumps(
                        {"trials": trials, "aggregate": aggregate(trials, planned_by_arm)},
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                return 2
            scratch = Path(tempfile.mkdtemp(prefix=f"qdo-bench-{arm}-{task.id}-"))
            db_path = scratch / "fixture.db"
            shutil.copy2(fixture, db_path)
            metadata = scratch / "metadata"
            if arm == "qdo-warm":
                populate_warm_metadata(db_path, metadata)
            prompt = prompt_for(arm, task, db_path, metadata)
            (scratch / "prompt.txt").write_text(prompt)
            env = {key: value for key, value in os.environ.items() if not key.startswith("QDO_")}
            env.update(
                {
                    "PATH": os.pathsep.join([str(REPO / ".venv" / "bin"), env.get("PATH", "")]),
                    "QDO_METADATA_DIR": str(metadata),
                }
            )
            start = time.monotonic()
            trial_budget = None
            if args.provider == "claude":
                assert per_trial_budget is not None
                assert args.max_total_budget_usd is not None
                trial_budget = min(
                    per_trial_budget,
                    args.max_total_budget_usd - total_cost,
                )
            final, stream, provider_meta = run_provider(
                args.provider,
                args.model,
                prompt,
                scratch,
                args.timeout_sec,
                trial_budget,
                env,
            )
            grade = grade_trial(
                task,
                answers[task.id],
                final,
                extract_commands(stream, args.provider),
                arm,
                db_path,
            )
            usage = provider_meta["usage"]
            reported_cost = (
                usage.get("total_cost_usd", usage.get("cost_usd", 0))
                if isinstance(usage, dict)
                else 0
            )
            total_cost += float(reported_cost or 0)
            trials.append(
                {
                    "task_id": task.id,
                    "arm": arm,
                    "provider": args.provider,
                    "model": args.model,
                    "duration_sec": round(time.monotonic() - start, 3),
                    "token_usage": normalize_usage(usage) if isinstance(usage, dict) else {},
                    "reported_cost_usd": reported_cost if args.provider == "claude" else None,
                    "provider_returncode": provider_meta["returncode"],
                    "provider_status": provider_meta["provider_status"],
                    **grade,
                }
            )
            artifact = run_dir / f"{arm}-{task.id}"
            shutil.copytree(scratch, artifact)
            shutil.rmtree(scratch)
            checkpoint.write_text(
                json.dumps(
                    {"trials": trials, "aggregate": aggregate(trials, planned_by_arm)}, indent=2
                ),
                encoding="utf-8",
            )
            if provider_meta["provider_status"] != "completed" or (
                args.provider == "claude" and total_cost >= args.max_total_budget_usd
            ):
                return 2
    payload = {
        "schema_version": VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "fixture": {"tasks": len(TASKS), "knowledge": KNOWLEDGE},
        "methodology": {
            "user_config_isolation": "Provider user configuration may still apply; no unproven provider flags are used."
        },
        "trials": trials,
        "aggregate": aggregate(trials, planned_by_arm),
    }
    out = run_dir / "results.json"
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    for arm, row in payload["aggregate"].items():
        if row["planned"]:
            print(
                f"{arm}: answer correct {row['answer_correct']}/{row['completed']}; grounded correct {row['grounded_correct']}/{row['completed']}; invalid identifiers {row['invalid_identifier_attempts']}/{row['completed']}; invalid literals {row['invalid_literal_attempts']}/{row['completed']}; recovery {row['recovered_after_invalid_attempt']}/{row['trials_with_invalid_attempt']}"
            )
    print(out)
    return (
        2
        if any(row["provider_failed"] or row["missing"] for row in payload["aggregate"].values())
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
