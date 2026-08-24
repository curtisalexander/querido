import json
import os
import subprocess
import sys
import textwrap

import pytest
from typer.testing import CliRunner

from querido import __version__
from querido.cli.main import app

runner = CliRunner()


def test_root_help_preserves_progressive_discovery_contract(monkeypatch: pytest.MonkeyPatch):
    """Root help promotes the stable core and omits hidden or experimental routes."""
    monkeypatch.delenv("QDO_EXPERIMENTAL", raising=False)
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert result.output.index("Start Here Commands") < result.output.index(
        "Investigate Deeper Commands"
    )
    for command in ("catalog", "context", "metadata", "query"):
        assert command in result.output
    for hidden in ("workflow", "session", "pivot", "overview"):
        assert hidden not in result.output
    assert "requires querido[snowflake]" in result.output
    assert "qdo catalog -c ./data.db" in result.output
    assert "qdo agent install skill" in result.output
    assert "provider-neutral coding-agent" in result.output


def test_experimental_mode_registers_unstable_commands(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("QDO_EXPERIMENTAL", "1")

    help_result = runner.invoke(app, ["--help"])
    assert help_result.exit_code == 0
    assert "Experimental Commands" in help_result.output
    assert "workflow" in help_result.output
    assert "session" in help_result.output

    workflow_result = runner.invoke(app, ["workflow", "spec"])
    assert workflow_result.exit_code == 0
    assert '"title": "qdo workflow"' in workflow_result.output


@pytest.mark.parametrize("command", ["workflow", "session"])
def test_experimental_commands_are_not_accepted_by_default(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.delenv("QDO_EXPERIMENTAL", raising=False)
    result = runner.invoke(app, [command, "--help"])
    assert result.exit_code != 0
    assert "No such command" in result.output


def test_session_reports_follow_the_experimental_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QDO_EXPERIMENTAL", raising=False)
    stable_help = runner.invoke(app, ["report", "--help"])
    rejected = runner.invoke(app, ["report", "session", "missing"])

    assert stable_help.exit_code == 0
    assert "session" not in stable_help.output
    assert rejected.exit_code != 0
    assert "No such command" in rejected.output

    monkeypatch.setenv("QDO_EXPERIMENTAL", "1")
    experimental_help = runner.invoke(app, ["report", "--help"])
    assert experimental_help.exit_code == 0
    assert "session" in experimental_help.output


def test_root_help_does_not_import_optional_dependencies():
    """Core CLI startup must work without importing any opt-in dependency."""
    script = textwrap.dedent(
        """
        import builtins
        import sys

        real_import = builtins.__import__
        blocked = {"duckdb", "snowflake", "pyarrow", "textual"}

        def guarded_import(name, *args, **kwargs):
            if name.split(".", 1)[0] in blocked:
                raise AssertionError(f"optional dependency imported during startup: {name}")
            return real_import(name, *args, **kwargs)

        builtins.__import__ = guarded_import

        from querido.cli.main import run

        sys.argv = ["qdo", "--help"]
        run()
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        check=False,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "Start Here Commands" in result.stdout


@pytest.mark.parametrize(
    ("args", "env"),
    [
        (["-f", "json", "inspect", "-t", "users"], None),
        (["inspect", "-t", "users"], {"QDO_FORMAT": "json"}),
    ],
)
def test_parser_errors_honor_the_json_contract(
    args: list[str], env: dict[str, str] | None
) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "querido", *args],
        capture_output=True,
        check=False,
        env=None if env is None else {**os.environ, **env},
        text=True,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert json.loads(result.stderr)["code"] == "USAGE_ERROR"


def test_json_runtime_error_keeps_nonzero_exit_code(tmp_path) -> None:
    missing = tmp_path / "missing.db"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "querido",
            "-f",
            "json",
            "preview",
            "-c",
            str(missing),
            "-t",
            "users",
        ],
        capture_output=True,
        check=False,
        text=True,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"] is True


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_flags_without_subcommand_exits_nonzero():
    # --show-sql with no subcommand must not silently exit 0; it shows help
    # and exits non-zero like no_args_is_help (L20).
    result = runner.invoke(app, ["--show-sql"])
    assert result.exit_code != 0
    assert "Usage" in result.output


def test_no_subcommand_does_not_break_version():
    # --version is eager and must still exit 0 even though it has no subcommand.
    result = runner.invoke(app, ["--show-sql", "--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_show_sql_flag(sqlite_path: str):
    result = runner.invoke(
        app, ["--show-sql", "preview", "-c", sqlite_path, "-t", "users", "--rows", "1"]
    )
    assert result.exit_code == 0
    assert "select" in result.output
    assert "limit" in result.output


def test_debug_flag(sqlite_path: str):
    result = runner.invoke(
        app, ["--debug", "preview", "-c", sqlite_path, "-t", "users", "--rows", "1"]
    )
    assert result.exit_code == 0
    assert "[qdo]" in result.output
    assert "Connection:" in result.output
    assert "Connected" in result.output


def test_no_debug_by_default(sqlite_path: str):
    result = runner.invoke(app, ["preview", "-c", sqlite_path, "-t", "users", "--rows", "1"])
    assert result.exit_code == 0
    assert "[qdo]" not in result.output


# completion tests live in test_completion.py (parametrized across shells).
